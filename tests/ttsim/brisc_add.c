/* SPDX-License-Identifier: Apache-2.0 */
/*
 * A real RV32 program executed by Wormhole BRISC via the tt-kmd UAPI.
 * Run on an otherwise idle, dedicated Wormhole device: tile (1,1) is reset.
 * No simulator library is linked or loaded by this guest program.
 */
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>
#include "ioctl.h"

#define WINDOW (1U << 20)
#define RESET_OFFSET (0x121b0 / 4)
#define RESET_ALL 0x47800U

struct window {
    /* Volatile preserves individual accesses to device MMIO registers. */
    volatile uint32_t *mem;
    uint32_t id;
};

static void fail(const char *what)
{
    perror(what);
    exit(1);
}

static struct window map_tile(int fd, uint64_t address)
{
    struct tenstorrent_allocate_tlb allocation = { .in.size = WINDOW };
    struct tenstorrent_configure_tlb configuration = {0};
    if (ioctl(fd, TENSTORRENT_IOCTL_ALLOCATE_TLB, &allocation)) {
        fail("allocate TLB");
    }
    configuration.in.id = allocation.out.id;
    configuration.in.config.addr = address;
    configuration.in.config.x_end = 1;
    configuration.in.config.y_end = 1;
    if (ioctl(fd, TENSTORRENT_IOCTL_CONFIGURE_TLB, &configuration)) {
        fail("configure TLB");
    }
    void *mapping = mmap(NULL, WINDOW, PROT_READ | PROT_WRITE, MAP_SHARED,
                         fd, allocation.out.mmap_offset_uc);
    if (mapping == MAP_FAILED) {
        fail("mmap TLB");
    }
    return (struct window){ mapping, allocation.out.id };
}

static void unmap_tile(int fd, struct window window)
{
    struct tenstorrent_free_tlb release = { .in.id = window.id };
    if (munmap((void *)window.mem, WINDOW) ||
        ioctl(fd, TENSTORRENT_IOCTL_FREE_TLB, &release))
        fail("free TLB");
}

int main(int argc, char **argv)
{
    const char *device = argc > 1 ? argv[1] : "/dev/tenstorrent/0";
    int fd = open(device, O_RDWR | O_CLOEXEC);
    struct tenstorrent_get_device_info info = {0};
    if (fd < 0) {
        fail("open device");
    }
    info.in.output_size_bytes = sizeof(info.out);
    if (ioctl(fd, TENSTORRENT_IOCTL_GET_DEVICE_INFO, &info)) {
        fail("get device info");
    }
    if (info.out.vendor_id != 0x1e52 || info.out.device_id != 0x401e) {
        fprintf(stderr, "Expected Wormhole, got %04x:%04x\n",
                info.out.vendor_id, info.out.device_id);
        return 1;
    }
    struct window l1 = map_tile(fd, 0);
    struct window regs = map_tile(fd, 0xffb00000ULL);
    /*
     * lui a0,0x10; lw a1,0(a0); lw a2,4(a0); add a3,a1,a2;
     * sw a3,8(a0); li a4,1; sw a4,12(a0); j .
     */
    const uint32_t program[] = {
        0x00010537, 0x00052583, 0x00452603, 0x00c586b3,
        0x00d52423, 0x00100713, 0x00e52623, 0x0000006f,
    };
    const uint32_t inputs[][2] = { {17, 25}, {0, 0}, {0xffffffff, 2} };
    int status = 0;
    for (unsigned test = 0; test < sizeof(inputs) / sizeof(inputs[0]); test++) {
        regs.mem[RESET_OFFSET] = RESET_ALL;
        for (unsigned i = 0; i < sizeof(program) / sizeof(program[0]); i++) {
            l1.mem[i] = program[i];
        }
        /* Volatile prevents caching a result updated by the device. */
        volatile uint32_t *data = l1.mem + 0x10000 / 4;
        data[0] = inputs[test][0];
        data[1] = inputs[test][1];
        data[2] = 0xdeadbeef;
        data[3] = 0;
        /* Reading back drains the posted MMIO writes before releasing BRISC. */
        if (data[0] != inputs[test][0] || data[1] != inputs[test][1]) {
            fprintf(stderr, "Input readback mismatch\n");
            status = 1;
            break;
        }
        regs.mem[RESET_OFFSET] = RESET_ALL & ~0x800U;
        unsigned polls;
        for (polls = 0; polls < 10000 && data[3] != 1; polls++) {
            usleep(1000);
        }
        uint32_t result = data[2];
        uint32_t expected = inputs[test][0] + inputs[test][1];
        regs.mem[RESET_OFFSET] = RESET_ALL;
        printf("BRISC_ADD test=%u a=%u b=%u "
               "expected=%u actual=%u complete=%u\n",
               test, inputs[test][0], inputs[test][1],
               expected, result, data[3]);
        if (polls == 10000 || result != expected) {
            status = 1;
            break;
        }
    }
    regs.mem[RESET_OFFSET] = RESET_ALL;
    unmap_tile(fd, regs);
    unmap_tile(fd, l1);
    close(fd);
    puts(status ? "TTSIM_COMPUTE_FAIL" : "TTSIM_COMPUTE_PASS");
    return status;
}
