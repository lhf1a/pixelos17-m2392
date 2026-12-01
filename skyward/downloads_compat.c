// Isolate DownloadProvider's SQLite database in the PixelOS mount namespace.
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <sys/fsuid.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/xattr.h>
#include <unistd.h>

static int open_downloads_dir(int package, const char *name, const struct stat *owner,
                              struct stat *info) {
    int created = mkdirat(package, name, 0771) == 0;
    if (!created && errno != EEXIST) return -1;
    int fd = openat(package, name, O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) return -1;
    if (fstat(fd, info) != 0) {
        int error = errno;
        close(fd);
        errno = error;
        return -1;
    }
    if (info->st_uid != owner->st_uid || info->st_gid != owner->st_gid) {
        close(fd);
        errno = EPERM;
        return -1;
    }
    if (created) {
        // Use the package's existing SELinux context, including the user's categories.
        char package_path[32], directory_path[32], label[256];
        snprintf(package_path, sizeof(package_path), "/proc/self/fd/%d", package);
        snprintf(directory_path, sizeof(directory_path), "/proc/self/fd/%d", fd);
        ssize_t length = getxattr(package_path, "security.selinux", label, sizeof(label));
        if (length < 0 || setxattr(directory_path, "security.selinux", label, length, 0) != 0) {
            int error = errno;
            close(fd);
            unlinkat(package, name, AT_REMOVEDIR);
            errno = error;
            return -1;
        }
    }
    return fd;
}

static int bind_downloads(int package, const struct stat *owner) {
    struct stat target_info, source_info;
    int target = open_downloads_dir(package, "databases", owner, &target_info);
    if (target < 0) return -1;
    int source = open_downloads_dir(package, ".pixelos17-downloads", owner, &source_info);
    int result = -1;
    if (source >= 0) {
        result = 0;
        if (source_info.st_dev != target_info.st_dev || source_info.st_ino != target_info.st_ino) {
            // Pin the directories so a pathname change cannot redirect the mount.
            char from[32], to[32];
            snprintf(from, sizeof(from), "/proc/self/fd/%d", source);
            snprintf(to, sizeof(to), "/proc/self/fd/%d", target);
            result = mount(from, to, NULL, MS_BIND, NULL);
        }
    }
    int error = errno;
    if (source >= 0) close(source);
    close(target);
    errno = error;
    return result;
}

int main(void) {
    const char *path = "/data/user/0/com.android.providers.downloads";
    int package = open(path, O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (package < 0 && errno == ENOENT) return 0;
    if (package < 0) {
        perror("open DownloadsProvider data directory");
        return 1;
    }
    struct stat owner;
    if (fstat(package, &owner) != 0 || owner.st_uid < 10000 ||
        owner.st_uid > 19999 || owner.st_gid != owner.st_uid) {
        close(package);
        fputs("unexpected DownloadsProvider data directory ownership\n", stderr);
        return 1;
    }

    // Keep the mount capability while using the package owner's filesystem permissions.
    setfsgid(owner.st_gid);
    setfsuid(owner.st_uid);
    umask(0);
    int result = -1;
    errno = EPERM;
    if ((uid_t)setfsuid(-1) == owner.st_uid && (gid_t)setfsgid(-1) == owner.st_gid) {
        result = bind_downloads(package, &owner);
    }
    int error = errno;
    setfsuid(0);
    setfsgid(0);
    close(package);

    if (result != 0) {
        errno = error;
        perror("isolate DownloadsProvider database");
        return 1;
    }
    return 0;
}
