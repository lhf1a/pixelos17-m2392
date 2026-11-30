// Host-built, static arm64 PID 1. Skyward already loaded the m2392 storage drivers.
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <ftw.h>
#include <limits.h>
#include <linux/loop.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/sendfile.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <unistd.h>
static const char *parts[]={"system","system_ext","product","vendor","odm","vendor_dlkm","system_dlkm"};
static void fail(const char *s){int e=errno;dprintf(2,"pixelos-stage: %s: %s\n",s,strerror(e));if(getpid()!=1)exit(1);for(;;)pause();}
static int copy_entry(const char *p,const struct stat *st,int type,struct FTW *walk){
 (void)walk; char to[PATH_MAX],buf[PATH_MAX];if(snprintf(to,sizeof(to),"/stage%s",p+strlen("/blueprint"))>=(int)sizeof(to))fail(p);
 if(type==FTW_D){if(mkdir(to,st->st_mode&07777)&&errno!=EEXIST)fail(to);}
 else if(type==FTW_SL){ssize_t n=readlink(p,buf,sizeof(buf)-1);if(n<0||n==(ssize_t)sizeof(buf)-1)fail(p);buf[n]=0;if(symlink(buf,to))fail(to);}
 else if(type==FTW_F && S_ISREG(st->st_mode)){int a=open(p,O_RDONLY),b=open(to,O_CREAT|O_EXCL|O_WRONLY,st->st_mode&07777);if(a<0||b<0)fail(p);ssize_t n;while((n=sendfile(b,a,NULL,1<<20))>0){}if(n<0||close(b))fail(to);close(a);}
 else fail(p);
 return 0;
}
static int slot_a(void){
 const char *files[]={"/proc/bootconfig","/proc/cmdline"};int found=0;
 for(int i=0;i<2;i++){FILE *f=fopen(files[i],"r");if(!f)continue;char *line=NULL;size_t size=0;
 while(getline(&line,&size,f)>0){char *s=line;while((s=strstr(s,"androidboot.slot_suffix"))){s+=strlen("androidboot.slot_suffix");while(*s==' ')s++;if(*s++!='=')continue;while(*s==' '||*s=='"')s++;if(strncmp(s,"_a",2)||!strchr("\" \t\r\n",s[2])){free(line);fclose(f);return 0;}found=1;}}free(line);fclose(f);}return found;
}
static dev_t loopdev(int index){
 char path[80]; unsigned maj,min;
 snprintf(path,sizeof(path),"/sys/block/loop%d/dev",index);
 FILE *f=fopen(path,"r");if(!f)fail(path);
 if(fscanf(f,"%u:%u",&maj,&min)!=2){errno=EINVAL;fail(path);}fclose(f);
 return makedev(maj,min);
}
int main(int argc,char **argv){
 if(argc==2&&!strcmp(argv[1],"--layout")){for(int i=0;i<7;i++)printf("%s loop%d\n",parts[i],8+i);return 0;}
 if(argc==2&&!strcmp(argv[1],"--loop-map")){for(int i=8;i<=14;i++){dev_t d=loopdev(i);printf("loop%d %u:%u\n",i,major(d),minor(d));}return 0;}
 if(getpid()!=1)return 2;
 if(!slot_a()){errno=EPERM;fail("requires slot _a");}
 umask(0);
 for(int i=0;i<7;i++){char src[96],dev[64];snprintf(src,sizeof(src),"/images/%s.img",parts[i]);snprintf(dev,sizeof(dev),"/dev/pixel-loop%d",8+i);
 if(mknod(dev,S_IFBLK|0600,loopdev(8+i)))fail(dev);
 int fd=open(src,O_RDONLY),ld=open(dev,O_RDONLY);if(fd<0||ld<0)fail(src);
 struct loop_config cfg={.fd=(unsigned)fd,.info={.lo_flags=LO_FLAGS_READ_ONLY}};
 if(ioctl(ld,LOOP_CONFIGURE,&cfg)<0)fail(dev);
 close(ld);close(fd);}
 if(mount("tmpfs","/stage","tmpfs",0,"mode=0755")||nftw("/blueprint",copy_entry,32,FTW_PHYS))fail("prepare Android ramdisk");
 // New first stage owns its own /dev, /proc and /sys. Its normal coldboot recreates loop nodes.
 if(chdir("/stage")||mount(".","/",NULL,MS_MOVE,NULL)||chroot(".")||chdir("/"))fail("switch root");
 execl("/init","/init",(char*)NULL);fail("/init");
}
