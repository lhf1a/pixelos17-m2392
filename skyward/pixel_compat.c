// Host-built, static arm64 early-boot helper for m2392 shared-/data PixelOS.
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <sys/xattr.h>
#include <unistd.h>

#define PERM_DIR "/data/misc_de/0/apexdata/com.android.permission"
#define COMPAT_DIR "/mnt/pixel-user0-compat"
#define PERM_CTX "u:object_r:apex_system_server_data_file:s0"
#define MAX_FILE_SIZE (64U * 1024U * 1024U)

typedef struct {
    uint8_t *p;
    size_t len;
} Str;

typedef struct {
    uint8_t c;
    int32_t name;
    int32_t str_val;
    const uint8_t *raw;
    size_t raw_len;
} Ev;

static void klog(const char *fmt, ...) {
    char buf[512];
    int n = snprintf(buf, sizeof(buf), "pixel-compat: ");
    va_list ap;
    va_start(ap, fmt);
    int m = vsnprintf(buf + n, sizeof(buf) - (size_t)n - 2, fmt, ap);
    va_end(ap);
    int total = n + (m > 0 ? m : 0);
    if (total >= (int)sizeof(buf) - 1) total = (int)sizeof(buf) - 2;
    buf[total++] = '\n';
    buf[total] = '\0';
    int fd = open("/dev/kmsg", O_WRONLY | O_CLOEXEC);
    if (fd >= 0) {
        ssize_t unused = write(fd, buf, (size_t)total);
        (void)unused;
        close(fd);
    }
    fprintf(stderr, "%s", buf);
}

static int rd_u16(const uint8_t *b, size_t n, size_t *off, uint16_t *out) {
    if (*off + 2 > n) return -1;
    *out = ((uint16_t)b[*off] << 8) | b[*off + 1];
    *off += 2;
    return 0;
}

static int add_str(Str **tab, size_t *cnt, size_t *cap, const uint8_t *p, size_t len, int32_t *idx) {
    if (*cnt == *cap) {
        size_t nc = *cap ? (*cap * 2) : 64;
        Str *nt = realloc(*tab, nc * sizeof(Str));
        if (!nt) return -1;
        *tab = nt;
        *cap = nc;
    }
    uint8_t *dup = malloc(len + 1);
    if (!dup) return -1;
    if (len) memcpy(dup, p, len);
    dup[len] = '\0';
    (*tab)[*cnt].p = dup;
    (*tab)[*cnt].len = len;
    *idx = (int32_t)(*cnt);
    (*cnt)++;
    return 0;
}

static int rd_intern(const uint8_t *b, size_t n, size_t *off, Str **tab, size_t *cnt, size_t *cap, int32_t *idx) {
    uint16_t v;
    if (rd_u16(b, n, off, &v) < 0) return -1;
    if (v < 0xFFFF) {
        if ((size_t)v >= *cnt) return -1;
        *idx = (int32_t)v;
        return 0;
    }
    uint16_t len;
    if (rd_u16(b, n, off, &len) < 0) return -1;
    if (*off + len > n) return -1;
    int r = add_str(tab, cnt, cap, b + *off, len, idx);
    *off += len;
    return r;
}

static int wr_u16(uint8_t **out, size_t *olen, size_t *ocap, uint16_t v) {
    if (*olen + 2 > *ocap) {
        size_t nc = *ocap ? (*ocap * 2) : 4096;
        while (nc < *olen + 2) nc *= 2;
        uint8_t *no = realloc(*out, nc);
        if (!no) return -1;
        *out = no;
        *ocap = nc;
    }
    (*out)[(*olen)++] = (uint8_t)(v >> 8);
    (*out)[(*olen)++] = (uint8_t)(v & 0xFF);
    return 0;
}

static int wr_bytes(uint8_t **out, size_t *olen, size_t *ocap, const uint8_t *p, size_t len) {
    if (*olen + len > *ocap) {
        size_t nc = *ocap ? (*ocap * 2) : 4096;
        while (nc < *olen + len) nc *= 2;
        uint8_t *no = realloc(*out, nc);
        if (!no) return -1;
        *out = no;
        *ocap = nc;
    }
    if (len) memcpy(*out + *olen, p, len);
    *olen += len;
    return 0;
}

static int filter_abx(const uint8_t *in, size_t in_len, uint8_t **out_buf, size_t *out_len, size_t *stripped) {
    if (in_len < 4 || memcmp(in, "ABX\0", 4) != 0) return -1;
    size_t off = 4;
    Str *tab = NULL;
    size_t tcnt = 0, tcap = 0;
    Ev *evs = NULL;
    size_t ecnt = 0, ecap = 0;
    int rc = -1;
    *stripped = 0;

    while (off < in_len) {
        uint8_t c = in[off++];
        uint8_t tok = c & 0x0F, typ = c >> 4;
        Ev ev = {.c = c, .name = -1, .str_val = -1, .raw = NULL, .raw_len = 0};
        if (tok == 2 || tok == 3 || tok == 15) {
            if (rd_intern(in, in_len, &off, &tab, &tcnt, &tcap, &ev.name) < 0) goto done;
        }
        if (tok == 15) {
            if (typ == 3) {
                if (rd_intern(in, in_len, &off, &tab, &tcnt, &tcap, &ev.str_val) < 0) goto done;
            } else if (typ == 2 || typ == 4 || typ == 5) {
                uint16_t l;
                if (rd_u16(in, in_len, &off, &l) < 0 || off + l > in_len) goto done;
                ev.raw = in + off;
                ev.raw_len = l;
                off += l;
            } else if (typ == 6 || typ == 7 || typ == 10) {
                if (off + 4 > in_len) goto done;
                ev.raw = in + off;
                ev.raw_len = 4;
                off += 4;
            } else if (typ == 8 || typ == 9 || typ == 11) {
                if (off + 8 > in_len) goto done;
                ev.raw = in + off;
                ev.raw_len = 8;
                off += 8;
            } else if (typ != 1 && typ != 12 && typ != 13) {
                goto done;
            }
        } else if (tok >= 4 && tok <= 10) {
            uint16_t l;
            if (rd_u16(in, in_len, &off, &l) < 0 || off + l > in_len) goto done;
            ev.raw = in + off;
            ev.raw_len = l;
            off += l;
        } else if (tok > 3) {
            goto done;
        }

        if (ecnt == ecap) {
            size_t nc = ecap ? (ecap * 2) : 256;
            Ev *ne = realloc(evs, nc * sizeof(Ev));
            if (!ne) goto done;
            evs = ne;
            ecap = nc;
        }
        evs[ecnt++] = ev;
    }

    int32_t *remap = malloc((tcnt ? tcnt : 1) * sizeof(int32_t));
    if (!remap) goto done;
    for (size_t i = 0; i < tcnt; i++) remap[i] = -1;
    size_t next_id = 0;

    uint8_t *out = malloc(in_len);
    size_t olen = 0, ocap = in_len;
    if (!out) {
        free(remap);
        goto done;
    }
    memcpy(out, "ABX\0", 4);
    olen = 4;

#define WR_INTERN(idx)                                                                               \
    do {                                                                                             \
        int32_t _id = (idx);                                                                         \
        if (_id < 0 || (size_t)_id >= tcnt) goto enc_err;                                            \
        if (remap[_id] >= 0) {                                                                       \
            if (wr_u16(&out, &olen, &ocap, (uint16_t)remap[_id]) < 0) goto enc_err;                  \
        } else {                                                                                     \
            if (next_id >= 0xFFFF) goto enc_err;                                                     \
            remap[_id] = (int32_t)(next_id++);                                                       \
            if (wr_u16(&out, &olen, &ocap, 0xFFFF) < 0 ||                                            \
                wr_u16(&out, &olen, &ocap, (uint16_t)tab[_id].len) < 0 ||                            \
                wr_bytes(&out, &olen, &ocap, tab[_id].p, tab[_id].len) < 0)                          \
                goto enc_err;                                                                        \
        }                                                                                            \
    } while (0)

    for (size_t i = 0; i < ecnt;) {
        const Ev *e = &evs[i];
        if ((e->c & 0x0F) == 2 && e->name >= 0 && tab[e->name].len == 6 &&
            memcmp(tab[e->name].p, "app-op", 6) == 0) {
            size_t j = i + 1;
            int drop = 0;
            while (j < ecnt && (evs[j].c & 0x0F) == 15) {
                if (evs[j].name >= 0 && tab[evs[j].name].len == 4 &&
                    memcmp(tab[evs[j].name].p, "name", 4) == 0) {
                    const uint8_t *vp = NULL;
                    size_t vl = 0;
                    if (evs[j].str_val >= 0) {
                        vp = tab[evs[j].str_val].p;
                        vl = tab[evs[j].str_val].len;
                    } else if ((evs[j].c >> 4) == 2) {
                        vp = evs[j].raw;
                        vl = evs[j].raw_len;
                    }
                    if (vp && vl >= 5 && memcmp(vp, "MIUI:", 5) == 0) drop = 1;
                }
                j++;
            }
            if (drop) {
                int depth = 1;
                size_t k = j;
                while (k < ecnt && depth > 0) {
                    uint8_t tk = evs[k].c & 0x0F;
                    if (tk == 2) depth++;
                    else if (tk == 3) depth--;
                    k++;
                }
                if (depth == 0) {
                    (*stripped)++;
                    i = k;
                    continue;
                }
            }
        }
        if (wr_bytes(&out, &olen, &ocap, &e->c, 1) < 0) goto enc_err;
        if (e->name >= 0) WR_INTERN(e->name);
        uint8_t tok = e->c & 0x0F, typ = e->c >> 4;
        if (tok == 15) {
            if (typ == 3) {
                WR_INTERN(e->str_val);
            } else if (typ == 2 || typ == 4 || typ == 5) {
                if (wr_u16(&out, &olen, &ocap, (uint16_t)e->raw_len) < 0 ||
                    wr_bytes(&out, &olen, &ocap, e->raw, e->raw_len) < 0)
                    goto enc_err;
            } else if (e->raw_len > 0) {
                if (wr_bytes(&out, &olen, &ocap, e->raw, e->raw_len) < 0) goto enc_err;
            }
        } else if (tok >= 4 && tok <= 10) {
            if (wr_u16(&out, &olen, &ocap, (uint16_t)e->raw_len) < 0 ||
                wr_bytes(&out, &olen, &ocap, e->raw, e->raw_len) < 0)
                goto enc_err;
        }
        i++;
    }
#undef WR_INTERN

    *out_buf = out;
    *out_len = olen;
    rc = 0;
    out = NULL;
enc_err:
    free(out);
    free(remap);
done:
    for (size_t i = 0; i < tcnt; i++) free(tab[i].p);
    free(tab);
    free(evs);
    return rc;
}

static int write_all(int fd, const uint8_t *buf, size_t len) {
    size_t off = 0;
    while (off < len) {
        ssize_t w = write(fd, buf + off, len - off);
        if (w <= 0) {
            if (w < 0 && errno == EINTR) continue;
            return -1;
        }
        off += (size_t)w;
    }
    return 0;
}

static int read_file_fd(int fd, size_t size, uint8_t **out) {
    if (size > MAX_FILE_SIZE) return -1;
    uint8_t *buf = malloc(size ? size : 1);
    if (!buf) return -1;
    size_t off = 0;
    while (off < size) {
        ssize_t r = read(fd, buf + off, size - off);
        if (r < 0) {
            if (errno == EINTR) continue;
            free(buf);
            return -1;
        }
        if (r == 0) break;
        off += (size_t)r;
    }
    if (off != size) {
        free(buf);
        return -1;
    }
    *out = buf;
    return 0;
}

static int copy_and_filter_as_system(void) {
    if (setgid(1000) != 0 || setuid(1000) != 0) {
        klog("setuid/setgid(1000) failed: %s", strerror(errno));
        return 10;
    }
    struct stat ast;
    if (stat(PERM_DIR "/access.abx", &ast) != 0) {
        if (errno == ENOENT) return 2;
        klog("stat access.abx failed: %s", strerror(errno));
        return 11;
    }
    DIR *d = opendir(PERM_DIR);
    if (!d) {
        klog("opendir %s failed: %s", PERM_DIR, strerror(errno));
        return 12;
    }
    struct dirent *de;
    while ((de = readdir(d)) != NULL) {
        if (!strcmp(de->d_name, ".") || !strcmp(de->d_name, "..")) continue;
        char src[PATH_MAX], dst[PATH_MAX];
        if (snprintf(src, sizeof(src), "%s/%s", PERM_DIR, de->d_name) >= (int)sizeof(src) ||
            snprintf(dst, sizeof(dst), "%s/%s", COMPAT_DIR, de->d_name) >= (int)sizeof(dst)) {
            closedir(d);
            return 13;
        }
        struct stat st;
        if (lstat(src, &st) != 0 || !S_ISREG(st.st_mode)) continue;
        int sfd = open(src, O_RDONLY | O_CLOEXEC);
        if (sfd < 0) {
            klog("open %s failed: %s", src, strerror(errno));
            closedir(d);
            return 14;
        }
        uint8_t *raw = NULL;
        if (read_file_fd(sfd, (size_t)st.st_size, &raw) < 0) {
            close(sfd);
            closedir(d);
            return 15;
        }
        close(sfd);

        const uint8_t *wbuf = raw;
        size_t wlen = (size_t)st.st_size;
        uint8_t *fbuf = NULL;
        if (!strcmp(de->d_name, "access.abx") || !strcmp(de->d_name, "access.abx.reservecopy")) {
            size_t stripped = 0;
            if (filter_abx(raw, (size_t)st.st_size, &fbuf, &wlen, &stripped) < 0) {
                klog("ABX parse failed for %s", src);
                free(raw);
                closedir(d);
                return 16;
            }
            wbuf = fbuf;
            if (!strcmp(de->d_name, "access.abx")) {
                klog("filtered access.abx: stripped %zu MIUI entries (%zu -> %zu bytes)",
                     stripped, (size_t)st.st_size, wlen);
            }
        }

        int dfd = open(dst, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, st.st_mode & 0777);
        if (dfd < 0) {
            klog("open %s failed: %s", dst, strerror(errno));
            free(fbuf);
            free(raw);
            closedir(d);
            return 17;
        }
        int wr_ok = (write_all(dfd, wbuf, wlen) == 0 && fchmod(dfd, st.st_mode & 0777) == 0 &&
                     fsetxattr(dfd, "security.selinux", PERM_CTX, sizeof(PERM_CTX), 0) == 0);
        if (!wr_ok) klog("write/chmod/xattr %s failed: %s", dst, strerror(errno));
        close(dfd);
        free(fbuf);
        free(raw);
        if (!wr_ok) {
            closedir(d);
            return 18;
        }
    }
    closedir(d);
    return 0;
}

static int self_test(void) {
    static const uint8_t sample[] = {
        'A', 'B', 'X', 0,
        0x00,
        0x02, 0xFF, 0xFF, 0x00, 0x06, 'a', 'p', 'p', '-', 'o', 'p',
        0x3F, 0xFF, 0xFF, 0x00, 0x04, 'n', 'a', 'm', 'e', 0xFF, 0xFF, 0x00, 0x0A, 'M', 'I', 'U', 'I', ':', '1', '0', '0', '0', '8',
        0x03, 0x00, 0x00,
        0x02, 0x00, 0x00,
        0x3F, 0x00, 0x01, 0xFF, 0xFF, 0x00, 0x0E, 'a', 'n', 'd', 'r', 'o', 'i', 'd', ':', 'c', 'a', 'm', 'e', 'r', 'a',
        0x03, 0x00, 0x00,
        0x01,
    };
    uint8_t *out = NULL;
    size_t olen = 0, stripped = 0;
    if (filter_abx(sample, sizeof(sample), &out, &olen, &stripped) != 0 || stripped != 1) return 1;
    if (memmem(out, olen, "MIUI:10008", 10) != NULL) return 1;
    if (memmem(out, olen, "android:camera", 14) == NULL) return 1;
    free(out);
    printf("self-test OK\n");
    return 0;
}

int main(int argc, char **argv) {
    if (argc == 2 && !strcmp(argv[1], "--self-test")) return self_test();

    struct stat dst_st, src_st;
    if (stat(PERM_DIR, &dst_st) != 0) {
        if (errno == ENOENT) {
            klog("%s missing; skipping", PERM_DIR);
            return 0;
        }
        klog("stat %s failed: %s", PERM_DIR, strerror(errno));
        return 1;
    }
    if (stat(COMPAT_DIR, &src_st) == 0 && src_st.st_dev == dst_st.st_dev && src_st.st_ino == dst_st.st_ino) {
        klog("already bind-mounted");
        return 0;
    }

    if (mkdir(COMPAT_DIR, 0771) != 0 && errno != EEXIST) {
        klog("mkdir %s failed: %s", COMPAT_DIR, strerror(errno));
        return 1;
    }
    if (chown(COMPAT_DIR, 0, 1000) != 0 || chmod(COMPAT_DIR, 0771) != 0 ||
        setxattr(COMPAT_DIR, "security.selinux", PERM_CTX, sizeof(PERM_CTX), 0) != 0) {
        klog("prepare %s failed: %s", COMPAT_DIR, strerror(errno));
        return 1;
    }

    pid_t pid = fork();
    if (pid < 0) {
        klog("fork failed: %s", strerror(errno));
        return 1;
    }
    if (pid == 0) _exit(copy_and_filter_as_system());

    int status = 0;
    if (waitpid(pid, &status, 0) < 0) {
        klog("waitpid failed: %s", strerror(errno));
        return 1;
    }
    if (WIFEXITED(status) && WEXITSTATUS(status) == 2) {
        klog("no access.abx yet; skipping bind mount");
        return 0;
    }
    if (!WIFEXITED(status) || WEXITSTATUS(status) != 0) {
        klog("compat copy/filter failed (status=%d)", status);
        return 1;
    }
    if (mount(COMPAT_DIR, PERM_DIR, NULL, MS_BIND, NULL) != 0) {
        klog("bind mount %s -> %s failed: %s", COMPAT_DIR, PERM_DIR, strerror(errno));
        return 1;
    }
    klog("AppOps compatibility view active on %s", PERM_DIR);
    return 0;
}
