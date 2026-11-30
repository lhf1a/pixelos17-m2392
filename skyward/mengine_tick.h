#pragma once
// Flyme mEngine transient values, scaled from the H4 bridge (no MIUI API).
struct M2392Tick { int durationMs; int strength; int frequency; };
constexpr M2392Tick m2392Tick(int requestedMs) {
    if (requestedMs < 4 || requestedMs > 40) return {requestedMs, 0, 0};
    // Compress the raw pulse to a single, short effect; vary its intensity
    // instead of keeping the motor energized for the whole original pulse.
    const int level = 34 + (requestedMs - 4) * 34 / 36;
    return {requestedMs < 12 ? requestedMs : 12, level, 82};
}
