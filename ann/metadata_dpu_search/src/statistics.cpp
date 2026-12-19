#include "statistics.hpp"

#include <cerrno>
#include <cstring>
#include <ctime>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <stdexcept>
#ifdef __linux__
#include <linux/perf_event.h>
#include <sys/ioctl.h>
#include <sys/syscall.h>
#include <unistd.h>
#endif

namespace {
std::string csv_field(const std::string& value) {
    std::string quoted = "\"";
    for (char character : value) {
        if (character == '"') quoted += '"';
        quoted += character;
    }
    return quoted + '"';
}
}

void Statistics::add(const std::string& name, const std::string& value,
                     const std::string& unit, const std::string& source) {
    metrics.push_back({name, value, unit, source});
}

void Statistics::number(const std::string& name, double value,
                        const std::string& unit, const std::string& source) {
    std::ostringstream formatted;
    formatted << std::fixed << std::setprecision(6) << value;
    add(name, formatted.str(), unit, source);
}

void Statistics::elapsed(const std::string& name, MeasurementClock::time_point start,
                         const std::string& source) {
    const double ms = std::chrono::duration<double, std::milli>(
        MeasurementClock::now() - start).count();
    number(name, ms, "ms wall", source);
}

void Statistics::report(const std::filesystem::path& path) const {
    if (!path.parent_path().empty()) std::filesystem::create_directories(path.parent_path());
    std::ofstream csv(path);
    if (!csv) throw std::runtime_error("cannot write statistics: " + path.string());
    csv << "metric,value,unit,source\n";
    std::cout << "Execution statistics: UPMEM SDK functional simulator host measurements\n";
    for (const auto& metric : metrics) {
        csv << csv_field(metric.name) << ',' << csv_field(metric.value) << ','
            << csv_field(metric.unit) << ',' << csv_field(metric.source) << '\n';
        std::cout << "  " << metric.name << ": " << metric.value << ' ' << metric.unit << '\n';
    }
    csv.close();
    if (!csv) throw std::runtime_error("failed writing statistics: " + path.string());
    std::cout << "Statistics CSV: " << std::filesystem::absolute(path).string() << '\n';
}

double process_cpu_ms() {
    const auto ticks = std::clock();
    if (ticks == static_cast<std::clock_t>(-1)) return -1;
    return 1000.0 * static_cast<double>(ticks) / CLOCKS_PER_SEC;
}

HardwareCycles::HardwareCycles() {
#ifdef __linux__
    perf_event_attr attributes{};
    attributes.type = PERF_TYPE_HARDWARE;
    attributes.size = sizeof(attributes);
    attributes.config = PERF_COUNT_HW_CPU_CYCLES;
    attributes.disabled = 1;
    attributes.exclude_kernel = 1;
    attributes.exclude_hv = 1;
    attributes.read_format = PERF_FORMAT_TOTAL_TIME_ENABLED | PERF_FORMAT_TOTAL_TIME_RUNNING;
    fd_ = static_cast<int>(syscall(SYS_perf_event_open, &attributes, 0, -1, -1, 0));
    if (fd_ < 0) {
        reason = std::string("perf_event_open: ") + std::strerror(errno);
    } else if (ioctl(fd_, PERF_EVENT_IOC_RESET, 0) != 0 ||
               ioctl(fd_, PERF_EVENT_IOC_ENABLE, 0) != 0) {
        reason = std::string("perf ioctl: ") + std::strerror(errno);
        close(fd_);
        fd_ = -1;
    }
#else
    reason = "Linux perf_event_open is unavailable on this platform";
#endif
}

HardwareCycles::~HardwareCycles() {
#ifdef __linux__
    if (fd_ >= 0) close(fd_);
#endif
}

std::optional<std::uint64_t> HardwareCycles::finish() {
#ifdef __linux__
    if (fd_ >= 0) {
        struct CounterRead { std::uint64_t cycles, enabled, running; } result{};
        if (ioctl(fd_, PERF_EVENT_IOC_DISABLE, 0) != 0 ||
            read(fd_, &result, sizeof(result)) != sizeof(result)) {
            reason = std::string("perf disable/read: ") + std::strerror(errno);
        } else if (result.running == 0 || result.running != result.enabled) {
            reason = "event was not continuously scheduled; no scaled estimate reported";
        } else {
            return result.cycles;
        }
    }
#endif
    return std::nullopt;
}
