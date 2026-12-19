#pragma once

#include <chrono>
#include <cstdint>
#include <filesystem>
#include <optional>
#include <string>
#include <vector>

using MeasurementClock = std::chrono::steady_clock;

struct Metric {
    std::string name;
    std::string value;
    std::string unit;
    std::string source;
};

struct Statistics {
    std::vector<Metric> metrics;
    void add(const std::string& name, const std::string& value,
             const std::string& unit, const std::string& source);
    void number(const std::string& name, double value,
                const std::string& unit, const std::string& source);
    void elapsed(const std::string& name, MeasurementClock::time_point start,
                 const std::string& source);
    void report(const std::filesystem::path& path) const;
};

double process_cpu_ms();

// Linux calling-thread hardware cycles; no estimation or multiplex scaling.
class HardwareCycles {
public:
    HardwareCycles();
    ~HardwareCycles();
    HardwareCycles(const HardwareCycles&) = delete;
    HardwareCycles& operator=(const HardwareCycles&) = delete;
    std::optional<std::uint64_t> finish();
    std::string reason;
private:
    int fd_{-1};
};
