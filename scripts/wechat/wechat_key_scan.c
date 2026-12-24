/*
 * wechat_key_scan.c - scan a running WeChat process for SQLCipher keys (macOS)
 *
 * WeChat 4.x keeps each database's key in memory as an SQLCipher raw-key string
 * of the form  x'<64 hex enc_key><32 hex salt>'  (the salt matches the first
 * 16 bytes of the corresponding .db file).  This tool walks the target's VM
 * regions, extracts every such pattern, and matches it to the db files under
 * db_storage by salt.
 *
 * Requires task_for_pid on the target.  For a non-root caller that means the
 * target is ad-hoc signed with com.apple.security.get-task-allow (or run this
 * binary as root).
 *
 * Build:  cc -O2 -o wechat_key_scan wechat_key_scan.c
 * Usage:  ./wechat_key_scan [--pid PID] [--db-root DIR] [--out keys.json]
 *
 * If --pid is omitted the main WeChat process is located with pgrep -x.
 * If --db-root is omitted, every account's db_storage under
 *   $HOME/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files
 * is used.
 */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <dirent.h>
#include <ftw.h>
#include <pwd.h>
#include <time.h>
#include <sys/stat.h>
#include <mach/mach.h>
#include <mach/mach_vm.h>

#define MAX_KEYS 512
#define MAX_DBS 1024
#define HEX_PATTERN_LEN 96 /* 64 hex key + 32 hex salt */
#define CHUNK_SIZE (2 * 1024 * 1024)

typedef struct {
    char key_hex[65];
    char salt_hex[33];
} key_entry_t;

static char g_db_salts[MAX_DBS][33];
static char g_db_names[MAX_DBS][512];
static int g_db_count = 0;

static int is_hex_char(unsigned char c) {
    return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') ||
           (c >= 'A' && c <= 'F');
}

/* Read the first 16 bytes of an encrypted db (= salt), returned as hex. */
static int read_db_salt(const char *path, char *salt_hex_out) {
    FILE *f = fopen(path, "rb");
    unsigned char header[16];
    if (!f) return -1;
    if (fread(header, 1, 16, f) != 16) {
        fclose(f);
        return -1;
    }
    fclose(f);
    if (memcmp(header, "SQLite format 3", 15) == 0) return -1; /* not encrypted */
    for (int i = 0; i < 16; i++) sprintf(salt_hex_out + i * 2, "%02x", header[i]);
    salt_hex_out[32] = '\0';
    return 0;
}

static const char *g_current_storage_prefix = NULL;

static int nftw_collect_db(const char *fpath, const struct stat *sb,
                           int typeflag, struct FTW *ftwbuf) {
    (void)sb;
    (void)ftwbuf;
    if (typeflag != FTW_F) return 0;
    size_t len = strlen(fpath);
    if (len < 4 || strcmp(fpath + len - 3, ".db") != 0) return 0;
    if (g_db_count >= MAX_DBS) return 0;

    char salt[33];
    if (read_db_salt(fpath, salt) != 0) return 0;

    strcpy(g_db_salts[g_db_count], salt);
    if (g_current_storage_prefix && strncmp(fpath, g_current_storage_prefix,
                                            strlen(g_current_storage_prefix)) == 0) {
        const char *rel = fpath + strlen(g_current_storage_prefix);
        while (*rel == '/') rel++;
        snprintf(g_db_names[g_db_count], sizeof(g_db_names[g_db_count]), "%s", rel);
    } else {
        const char *slash = strrchr(fpath, '/');
        snprintf(g_db_names[g_db_count], sizeof(g_db_names[g_db_count]), "%s",
                 slash ? slash + 1 : fpath);
    }
    g_db_count++;
    return 0;
}

static void collect_dbs_from_storage(const char *storage_path) {
    g_current_storage_prefix = storage_path;
    nftw(storage_path, nftw_collect_db, 20, FTW_PHYS);
    g_current_storage_prefix = NULL;
}

static pid_t find_wechat_pid(void) {
    FILE *fp = popen("pgrep -x WeChat | head -1", "r");
    char buf[64];
    pid_t pid = -1;
    if (!fp) return -1;
    if (fgets(buf, sizeof(buf), fp)) pid = atoi(buf);
    pclose(fp);
    return pid;
}

int main(int argc, char *argv[]) {
    pid_t pid = -1;
    const char *db_root = NULL;
    const char *out_path = "all_keys.json";

    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--pid") == 0 && i + 1 < argc) pid = atoi(argv[++i]);
        else if (strcmp(argv[i], "--db-root") == 0 && i + 1 < argc) db_root = argv[++i];
        else if (strcmp(argv[i], "--out") == 0 && i + 1 < argc) out_path = argv[++i];
        else if (strcmp(argv[i], "--help") == 0 || strcmp(argv[i], "-h") == 0) {
            fprintf(stderr, "usage: %s [--pid PID] [--db-root DIR] [--out FILE]\n", argv[0]);
            return 0;
        } else {
            fprintf(stderr, "unknown argument: %s\n", argv[i]);
            return 64;
        }
    }
    if (pid <= 0) pid = find_wechat_pid();
    if (pid <= 0) {
        fprintf(stderr, "WeChat is not running (no PID)\n");
        return 1;
    }

    printf("WeChat PID: %d\n", pid);

    /* Collect DB salts first so the report can match keys to files. */
    printf("Collecting db salts...\n");
    if (db_root) {
        collect_dbs_from_storage(db_root);
    } else {
        const char *home = getenv("HOME");
        char base[1024];
        snprintf(base, sizeof(base),
                 "%s/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files",
                 home ? home : "");
        DIR *d = opendir(base);
        if (!d) {
            fprintf(stderr, "cannot open %s\n", base);
            return 1;
        }
        struct dirent *ent;
        while ((ent = readdir(d)) != NULL) {
            if (ent->d_name[0] == '.') continue;
            char storage[1536];
            struct stat st;
            snprintf(storage, sizeof(storage), "%s/%s/db_storage", base, ent->d_name);
            if (stat(storage, &st) == 0 && S_ISDIR(st.st_mode))
                collect_dbs_from_storage(storage);
        }
        closedir(d);
    }
    printf("Found %d encrypted db files\n", g_db_count);
    for (int i = 0; i < g_db_count; i++)
        printf("  %-45s salt=%s\n", g_db_names[i], g_db_salts[i]);

    /* Get the target task port. */
    mach_port_t task;
    kern_return_t kr = task_for_pid(mach_task_self(), pid, &task);
    if (kr != KERN_SUCCESS) {
        fprintf(stderr, "task_for_pid failed: %d (%s)\n", kr,
                mach_error_string(kr));
        fprintf(stderr,
                "Need either root, or WeChat ad-hoc signed with "
                "com.apple.security.get-task-allow.\n");
        return 2;
    }
    printf("Got task port: %u\n", task);

    /* Scan readable memory regions. */
    key_entry_t keys[MAX_KEYS];
    int key_count = 0;
    size_t total_scanned = 0;
    int region_count = 0;

    mach_vm_address_t addr = 0;
    while (1) {
        mach_vm_size_t size = 0;
        vm_region_basic_info_data_64_t info;
        mach_msg_type_number_t info_count = VM_REGION_BASIC_INFO_COUNT_64;
        mach_port_t obj_name;
        kr = mach_vm_region(task, &addr, &size, VM_REGION_BASIC_INFO_64,
                            (vm_region_info_t)&info, &info_count, &obj_name);
        if (kr != KERN_SUCCESS) break;
        if (size == 0) {
            addr++;
            continue;
        }
        if (info.protection & VM_PROT_READ) {
            region_count++;
            mach_vm_address_t ca = addr;
            while (ca < addr + size) {
                mach_vm_size_t cs = addr + size - ca;
                if (cs > CHUNK_SIZE) cs = CHUNK_SIZE;
                vm_offset_t data;
                mach_msg_type_number_t dc;
                kr = mach_vm_read(task, ca, cs, &data, &dc);
                if (kr == KERN_SUCCESS) {
                    unsigned char *buf = (unsigned char *)data;
                    total_scanned += dc;
                    for (size_t i = 0; i + HEX_PATTERN_LEN + 3 < dc; i++) {
                        if (buf[i] != 'x' || buf[i + 1] != '\'') continue;
                        int valid = 1;
                        for (int j = 0; j < HEX_PATTERN_LEN; j++) {
                            if (!is_hex_char(buf[i + 2 + j])) {
                                valid = 0;
                                break;
                            }
                        }
                        if (!valid) continue;
                        if (buf[i + 2 + HEX_PATTERN_LEN] != '\'') continue;

                        char key_hex[65], salt_hex[33];
                        memcpy(key_hex, buf + i + 2, 64);
                        key_hex[64] = '\0';
                        memcpy(salt_hex, buf + i + 2 + 64, 32);
                        salt_hex[32] = '\0';
                        for (int j = 0; j < 64; j++)
                            if (key_hex[j] >= 'A' && key_hex[j] <= 'F') key_hex[j] += 32;
                        for (int j = 0; j < 32; j++)
                            if (salt_hex[j] >= 'A' && salt_hex[j] <= 'F') salt_hex[j] += 32;

                        int dup = 0;
                        for (int k = 0; k < key_count; k++) {
                            if (strcmp(keys[k].key_hex, key_hex) == 0 &&
                                strcmp(keys[k].salt_hex, salt_hex) == 0) {
                                dup = 1;
                                break;
                            }
                        }
                        if (dup) continue;
                        if (key_count < MAX_KEYS) {
                            strcpy(keys[key_count].key_hex, key_hex);
                            strcpy(keys[key_count].salt_hex, salt_hex);
                            key_count++;
                        }
                    }
                    mach_vm_deallocate(mach_task_self(), data, dc);
                }
                if (cs > HEX_PATTERN_LEN + 3) ca += cs - (HEX_PATTERN_LEN + 3);
                else ca += cs;
            }
        }
        addr += size;
    }

    printf("Scan complete: %zu MB scanned, %d regions, %d unique key/salt pairs\n",
           total_scanned / 1024 / 1024, region_count, key_count);

    /* Match keys to DBs by salt, report. */
    int matched = 0;
    printf("\n%-45s %-64s %s\n", "Database", "Key", "Salt");
    for (int i = 0; i < key_count; i++) {
        const char *db = NULL;
        for (int j = 0; j < g_db_count; j++) {
            if (strcmp(keys[i].salt_hex, g_db_salts[j]) == 0) {
                db = g_db_names[j];
                matched++;
                break;
            }
        }
        if (db)
            printf("%-45s %-64s %s\n", db, keys[i].key_hex, keys[i].salt_hex);
    }
    printf("Matched %d of %d keys to db_storage files\n", matched, key_count);

    /* Write JSON: { "<rel path under db_storage>": {"enc_key": "<hex>", "salt": "<hex>"},
     *               "_unmatched": [{"enc_key":..., "salt":...}, ...] } */
    FILE *fp = fopen(out_path, "w");
    if (!fp) {
        fprintf(stderr, "cannot write %s\n", out_path);
        return 1;
    }
    time_t now = time(NULL);
    char ts[64];
    strftime(ts, sizeof(ts), "%Y-%m-%dT%H:%M:%S%z", localtime(&now));
    fprintf(fp, "{\n");
    fprintf(fp, "  \"_meta\": {\"source\": \"wechat_key_scan\", \"pid\": %d, \"scanned_at\": \"%s\", \"matched\": %d, \"total\": %d},\n",
            pid, ts, matched, key_count);
    int first = 1;
    for (int i = 0; i < key_count; i++) {
        const char *db = NULL;
        for (int j = 0; j < g_db_count; j++) {
            if (strcmp(keys[i].salt_hex, g_db_salts[j]) == 0) {
                db = g_db_names[j];
                break;
            }
        }
        if (!db) continue;
        fprintf(fp, "%s  \"%s\": {\"enc_key\": \"%s\", \"salt\": \"%s\"}",
                first ? "" : ",\n", db, keys[i].key_hex, keys[i].salt_hex);
        first = 0;
    }
    /* Unmatched keys may still be useful (e.g. key rotated, db not yet flushed). */
    int firstu = 1;
    fprintf(fp, ",\n  \"_unmatched\": [");
    for (int i = 0; i < key_count; i++) {
        int found = 0;
        for (int j = 0; j < g_db_count; j++)
            if (strcmp(keys[i].salt_hex, g_db_salts[j]) == 0) found = 1;
        if (found) continue;
        fprintf(fp, "%s{\"enc_key\": \"%s\", \"salt\": \"%s\"}",
                firstu ? "" : ", ", keys[i].key_hex, keys[i].salt_hex);
        firstu = 0;
    }
    fprintf(fp, "]\n}\n");
    fclose(fp);
    printf("Wrote %s\n", out_path);
    return matched > 0 ? 0 : 3;
}
