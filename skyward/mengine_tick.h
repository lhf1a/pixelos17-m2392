#pragma once
// Flyme mEngine transient values calibrated to stock Flyme 12.5.1 /vendor/etc/aac/*.he
// (A_simple_password.he: 75/75, D_click.he: 100/75) without double attenuation.
struct M2392Tick { int durationMs; int strength; int frequency; };
constexpr M2392Tick m2392Tick(int requestedMs) {
    if (requestedMs < 4 || requestedMs > 40) return {requestedMs, 0, 0};
    // Map short 4..40ms UI/IME one-shots (e.g. Gboard 26ms) to crisp Flyme mEngine
    // transients (68..100 intensity at 74Hz resonant sharpness).
    const int level = 68 + (requestedMs - 4) * 32 / 36;
    return {requestedMs < 15 ? requestedMs : 15, level, 74};
}
