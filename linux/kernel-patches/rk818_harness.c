/* SPDX-License-Identifier: GPL-2.0-only */
/* Synthetic register fixtures. No hardware access. */
#include <assert.h>
#include <errno.h>
#include <limits.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef uint8_t u8;
static unsigned long jiffies;
static int warnings, errors, checks;
#define dev_warn(dev, ...) ((void)(dev), warnings++)
#define dev_err(dev, ...) ((void)(dev), errors++)
#define msecs_to_jiffies(ms) ((unsigned long)(ms))
#define time_after_eq(a, b) ((long)((a) - (b)) >= 0)
#define CHECK(condition) do { assert(condition); checks++; } while (0)

struct regmap {
    u8 registers[256];
    int operation, writes, fail_at, fail_again, corrupt_at;
    bool partial_write;
};
struct rk808 { struct regmap *regmap; };
struct rk818_charger {
    void *dev;
    struct rk808 *rk808;
    bool low_voltage_pending;
    unsigned long low_voltage_since;
    int voltage_min_design_uv;
};

static int get_unaligned_be16(const u8 *p) { return (p[0] << 8) | p[1]; }
static void put_unaligned_be16(int value, u8 *p) { p[0] = value >> 8; p[1] = value; }
static bool failed(struct regmap *map)
{
    map->operation++;
    return map->operation == map->fail_at || map->operation == map->fail_again;
}
static int regmap_read(struct regmap *map, unsigned int reg, unsigned int *value)
{
    if (failed(map)) return -EIO;
    *value = map->registers[reg];
    return 0;
}
static int regmap_bulk_read(struct regmap *map, unsigned int reg, u8 *data, size_t size)
{
    if (failed(map)) return -EIO;
    assert(reg + size <= sizeof(map->registers));
    memcpy(data, map->registers + reg, size);
    if (map->operation == map->corrupt_at) data[size - 1] ^= 1;
    return 0;
}
static int regmap_bulk_write(struct regmap *map, unsigned int reg, const u8 *data, size_t size)
{
    /* Calibration must never write charger limits, capacity or other registers. */
    assert(reg == RK818_CAL_OFFSET_REGH && size == 2);
    map->writes++;
    if (failed(map)) {
        if (map->partial_write) map->registers[reg] = data[0];
        return -EIO;
    }
    memcpy(map->registers + reg, data, size);
    return 0;
}

/* INSERT_PATCHED_FUNCTIONS */

static struct regmap map;
static struct rk808 pmic = { .regmap = &map };
static struct rk818_charger charger = { .rk808 = &pmic, .voltage_min_design_uv = 3400000 };

static void setup(int ioffset, int poffset, int old)
{
    memset(&map, 0, sizeof(map));
    put_unaligned_be16(ioffset, &map.registers[RK818_IOFFSET_REGH]);
    map.registers[RK818_POFFSET_REG] = poffset;
    put_unaligned_be16(old, &map.registers[RK818_CAL_OFFSET_REGH]);
    warnings = errors = 0;
}
static int offset(void) { return get_unaligned_be16(&map.registers[RK818_CAL_OFFSET_REGH]); }

int main(void)
{
    /* Normal startup, stored and default POFFSET, and idempotent refresh. */
    setup(0x800, 0x32, 0);
    CHECK(rk818_calibrate_current(&charger, true) == 0);
    CHECK(offset() == 0x832 && map.writes == 1);
    setup(0x810, 3, 0x832);
    CHECK(rk818_calibrate_current(&charger, false) == 0);
    CHECK(offset() == 0x813);
    setup(0x800, 0, 0);
    CHECK(rk818_calibrate_current(&charger, true) == 0);
    CHECK(offset() == 0x82a);
    setup(0x800, 0x32, 0x832);
    CHECK(rk818_calibrate_current(&charger, false) == 0 && map.writes == 0);

    /* BSP boot fallback is distinct from a failed read and periodic validation. */
    for (int input = 0; input <= 0xffff; input += 0xffff) {
        setup(input, 1, 0x810);
        CHECK(rk818_calibrate_current(&charger, true) == 0);
        CHECK(offset() == RK818_DEFAULT_COFFSET && warnings == 1);
        setup(input, 1, 0x810);
        CHECK(rk818_calibrate_current(&charger, false) == -ERANGE);
        CHECK(offset() == 0x810 && map.writes == 0);
    }
    for (int target = RK818_MIN_COFFSET; target <= RK818_MAX_COFFSET;
         target += RK818_MAX_COFFSET - RK818_MIN_COFFSET) {
        setup(target - 1, 1, 0);
        CHECK(rk818_calibrate_current(&charger, false) == 0);
        CHECK(offset() == target);
    }
    for (int step = 1; step <= 3; step++) {
        setup(0x800, 0x32, 0x810); map.fail_at = step;
        CHECK(rk818_calibrate_current(&charger, true) == -EIO);
        CHECK(offset() == 0x810 && map.writes == 0 && warnings == 0);
    }
    /* Partial write, readback failure and mismatched readback restore old bytes. */
    for (int step = 4; step <= 5; step++) {
        setup(0x800, 0x32, 0x780); map.fail_at = step; map.partial_write = true;
        CHECK(rk818_calibrate_current(&charger, false) == -EIO);
        CHECK(offset() == 0x780 && map.writes == 2);
    }
    setup(0x800, 0x32, 0x780); map.corrupt_at = 5;
    CHECK(rk818_calibrate_current(&charger, false) == -EIO);
    CHECK(offset() == 0x780 && map.writes == 2);
    setup(0x800, 0x32, 0x780); map.fail_at = 4; map.fail_again = 5;
    CHECK(rk818_calibrate_current(&charger, false) == -EIO);
    CHECK(errors == 1);

    /* Unplugged low voltage cannot be vetoed by a falsely positive current. */
    charger.low_voltage_pending = false; jiffies = 10;
    CHECK(!rk818_check_low_voltage(&charger, 3380000, 900000, false));
    CHECK(charger.low_voltage_pending);
    jiffies += RK818_GAUGE_CORRECTION_MS - 1;
    CHECK(!rk818_check_low_voltage(&charger, 3380000, 900000, false));
    jiffies++;
    CHECK(rk818_check_low_voltage(&charger, 3380000, 900000, false));
    CHECK(!rk818_check_low_voltage(&charger, 3700000, 900000, false));
    CHECK(!charger.low_voltage_pending);
    CHECK(rk818_check_low_voltage(&charger, 3200000, 900000, false));
    CHECK(!rk818_check_low_voltage(&charger, 3200000, 900000, true));
    CHECK(!charger.low_voltage_pending);
    CHECK(rk818_check_low_voltage(&charger, 3200000, -200000, true));
    charger.low_voltage_pending = false; jiffies = ULONG_MAX - 1000;
    CHECK(!rk818_check_low_voltage(&charger, 3380000, 0, false));
    jiffies += RK818_GAUGE_CORRECTION_MS;
    CHECK(rk818_check_low_voltage(&charger, 3380000, 0, false));
    printf("RK818 helper checks passed: %d (synthetic data, no hardware access)\n", checks);
    return 0;
}
