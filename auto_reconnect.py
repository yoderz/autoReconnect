#!/usr/bin/env python3
"""
Auto Reconnect Script
Pings www.google.com and reconnects WiFi if 4 consecutive failures occur.
IMPROVED: Checks for available WiFi signals before attempting to connect to a new SSID.
"""

import subprocess
import time
import sys
import re
import csv
import os
import ctypes
import winsound
from ctypes import wintypes
from collections import deque
from datetime import datetime, timedelta


# In-memory per-hour statistics
# Key: datetime truncated to hour (YYYY-mm-dd HH:00)
# Value: {"latencies": [ms, ...], "resets": int}
hourly_stats = {}

# Reset/SSID tracking (based on initial SSID, resets, and periodic checks)
reset_events = []  # list of (datetime, ssid)
script_start_time = None
current_ssid = "unknown"

# Hourly CSV summary log
HOURLY_CSV_LOG_PATH = "auto_reconnect_hourly.csv"

# Persistent SSID usage log (across runs)
SSID_USAGE_CSV_PATH = "ssid_usage.csv"


def play_success_chime():
    """Gentle chime for a successful reconnect."""
    try:
        winsound.MessageBeep(winsound.MB_ICONASTERISK)
    except Exception:
        pass


def play_failure_beep():
    """Quiet/plain beep for a reconnect failure."""
    try:
        # Short low-ish tone; volume is controlled by system settings.
        winsound.Beep(440, 120)
    except Exception:
        try:
            winsound.MessageBeep(winsound.MB_ICONHAND)
        except Exception:
            pass


def load_ssid_usage_csv(path=SSID_USAGE_CSV_PATH):
    """
    Load SSID usage from CSV.
    Format: SSID,Hours used,Total Resets
    Returns dict: {ssid: {"hours_used": float, "total_resets": int}}
    """
    data = {}
    if not os.path.exists(path):
        return data

    try:
        with open(path, mode="r", newline="", encoding="utf-8") as f:
            reader = csv.reader(f)
            for row in reader:
                if not row:
                    continue
                if row[0].strip().lower() == "ssid":
                    continue
                if len(row) < 3:
                    continue
                ssid = row[0].strip()
                if not ssid:
                    continue
                try:
                    hours_used = float(row[1])
                except Exception:
                    hours_used = 0.0
                try:
                    total_resets = int(float(row[2]))
                except Exception:
                    total_resets = 0

                data[ssid] = {"hours_used": hours_used, "total_resets": total_resets}
    except Exception as e:
        print(f"Error reading SSID usage CSV: {e}")

    return data


def write_ssid_usage_csv(data, path=SSID_USAGE_CSV_PATH):
    """Write SSID usage CSV sorted by hours_used descending."""
    try:
        rows = sorted(
            ((ssid, v.get("hours_used", 0.0), v.get("total_resets", 0)) for ssid, v in data.items()),
            key=lambda r: (r[1], r[2], r[0]),
            reverse=True,
        )
        with open(path, mode="w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["SSID", "Hours used", "Total Resets"])
            for ssid, hours_used, total_resets in rows:
                writer.writerow([ssid, f"{hours_used:.4f}", int(total_resets)])
        print_ssid_usage_list(rows)
    except Exception as e:
        print(f"Error writing SSID usage CSV: {e}")


def print_ssid_usage_list(rows):
    """Print SSID usage rows after saving to CSV."""
    timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
    if not rows:
        print(f"[{timestamp}] SSID usage saved: (empty)")
        return
    print(f"[{timestamp}] SSID usage saved:")
    for ssid, hours_used, total_resets in rows:
        print(f"  {ssid}: {hours_used:.4f} hours, {int(total_resets)} resets")


def _ensure_hourly_csv_header():
    if os.path.exists(HOURLY_CSV_LOG_PATH):
        return
    try:
        with open(HOURLY_CSV_LOG_PATH, mode="w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(
                [
                    "date",
                    "hour",
                    "ping_count",
                    "latency_min_ms",
                    "latency_q1_ms",
                    "latency_median_ms",
                    "latency_q3_ms",
                    "latency_max_ms",
                    "wifi_resets",
                    "ssid",
                    "ssid_minutes",
                ]
            )
    except Exception as e:
        print(f"Error initializing hourly CSV log: {e}")


def log_hourly_to_csv(hour, stats, summary, ssid_minutes):
    """Append one row per SSID for this hour to the hourly CSV log."""
    try:
        _ensure_hourly_csv_header()
        date_str = hour.strftime("%Y-%m-%d")
        hour_label = hour.strftime("%H:00")
        ping_count = len(stats["latencies"])

        with open(HOURLY_CSV_LOG_PATH, mode="a", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            if ssid_minutes:
                for ssid, minutes in ssid_minutes.items():
                    writer.writerow(
                        [
                            date_str,
                            hour_label,
                            ping_count,
                            "" if summary is None else summary["min"],
                            "" if summary is None else summary["q1"],
                            "" if summary is None else summary["median"],
                            "" if summary is None else summary["q3"],
                            "" if summary is None else summary["max"],
                            stats["resets"],
                            ssid,
                            int(round(minutes)),
                        ]
                    )
            else:
                # No SSID info; still log one row
                writer.writerow(
                    [
                        date_str,
                        hour_label,
                        ping_count,
                        "" if summary is None else summary["min"],
                        "" if summary is None else summary["q1"],
                        "" if summary is None else summary["median"],
                        "" if summary is None else summary["q3"],
                        "" if summary is None else summary["max"],
                        stats["resets"],
                        "",
                        "",
                    ]
                )
    except Exception as e:
        print(f"Error writing hourly CSV log: {e}")


def _current_hour_key():
    now = datetime.now()
    return now.replace(minute=0, second=0, microsecond=0)


def record_latency(latency_ms):
    """Record a single successful ping latency (in ms) in the current hour."""
    if latency_ms is None:
        return
    key = _current_hour_key()
    stats = hourly_stats.setdefault(key, {"latencies": [], "resets": 0})
    stats["latencies"].append(latency_ms)


def record_reset():
    """Record that a WiFi reset was attempted in the current hour."""
    key = _current_hour_key()
    stats = hourly_stats.setdefault(key, {"latencies": [], "resets": 0})
    stats["resets"] += 1


def record_ssid_event(when, ssid):
    """Record that from `when` onward we are on `ssid` (until the next event)."""
    global current_ssid
    current_ssid = ssid or "unknown"
    reset_events.append((when, current_ssid))


def _hour_window(dt):
    start = dt.replace(minute=0, second=0, microsecond=0)
    end = start.replace(minute=59, second=59, microsecond=999999)
    return start, end


def _summarize_latencies(latencies):
    """Return min, q1, median, q3, max for a list of latencies."""
    if not latencies:
        return None
    values = sorted(latencies)
    n = len(values)

    def idx(p):
        # Simple percentile index: 0 <= index <= n-1
        return int(round((n - 1) * p))

    return {
        "min": values[0],
        "q1": values[idx(0.25)],
        "median": values[idx(0.5)],
        "q3": values[idx(0.75)],
        "max": values[-1],
    }


def print_last_hours_summary(max_hours=4):
    """
    Print a summary log for up to the last `max_hours` hour buckets,
    including the current (possibly partial) hour.
    """
    if not hourly_stats:
        print("\nNo latency statistics collected.")
        return

    current_hour = _current_hour_key()
    hours = sorted(h for h in hourly_stats.keys() if h <= current_hour)
    if not hours:
        print("\nNo latency statistics collected.")
        return

    # Last `max_hours` buckets: typically current hour + previous 3
    selected = hours[-max_hours:]

    print("\n================ Hourly Latency Summary ================")
    for hour in selected:
        stats = hourly_stats[hour]
        date_label = hour.strftime("%Y-%m-%d %H:00")
        summary = _summarize_latencies(stats["latencies"])

        # Compute SSID usage minutes for this hour
        hour_start = hour
        hour_end = hour_start.replace(minute=59, second=59, microsecond=999999)
        ssid_minutes = compute_ssid_minutes_for_hour(hour_start, hour_end)

        print(f"\n{date_label}")
        if summary:
            print(f"  pings: {len(stats['latencies'])}")
            print(
                "  latency (ms): "
                f"min={summary['min']} "
                f"q1={summary['q1']} "
                f"median={summary['median']} "
                f"q3={summary['q3']} "
                f"max={summary['max']}"
            )
        else:
            print("  pings: 0 (no successful latency measurements)")

        print(f"  wifi resets: {stats['resets']}")

        if ssid_minutes:
            print("  SSID usage (minutes):")
            for ssid, minutes in ssid_minutes.items():
                print(f"    {ssid}: {minutes:.1f}")
        else:
            print("  SSID usage: (no SSID data)")

        # Log to CSV as well
        log_hourly_to_csv(hour, stats, summary, ssid_minutes)

    print("========================================================\n")


def compute_ssid_minutes_for_hour(hour_start, hour_end):
    """
    Estimate how many minutes each SSID was used in [hour_start, hour_end],
    based only on reset events (and the initial SSID event).
    """
    if script_start_time is None or not reset_events:
        return {}

    # Ensure events are in chronological order
    events = sorted(reset_events, key=lambda e: e[0])

    # Determine SSID active at the start of this hour
    current_ssid = "unknown"
    for when, ssid in events:
        if when <= hour_start:
            current_ssid = ssid or "unknown"
        else:
            break

    # Don't attribute time beyond when the script actually stopped running
    effective_end = min(hour_end, datetime.now())

    # Start time for this hour's accounting
    cursor = max(script_start_time, hour_start)
    if cursor > effective_end:
        return {}

    minutes_per_ssid = {}

    # Iterate over events inside this hour
    for when, ssid in events:
        if when <= cursor:
            continue
        if when > effective_end:
            break

        # Time from cursor until this event belongs to current_ssid
        segment_end = when
        if segment_end > effective_end:
            segment_end = effective_end

        if segment_end > cursor:
            delta_minutes = (segment_end - cursor).total_seconds() / 60.0
            minutes_per_ssid[current_ssid] = minutes_per_ssid.get(current_ssid, 0.0) + delta_minutes

        # Move cursor and switch SSID
        cursor = when
        current_ssid = ssid or "unknown"

    # Final segment until end of hour (or script end)
    if cursor < effective_end:
        delta_minutes = (effective_end - cursor).total_seconds() / 60.0
        minutes_per_ssid[current_ssid] = minutes_per_ssid.get(current_ssid, 0.0) + delta_minutes

    # Filter out zero-minute entries
    return {k: v for k, v in minutes_per_ssid.items() if v > 0}


def finalize_hour_to_ssid_usage(hour_start, hour_end, ssid_usage, resets_this_hour):
    """
    Update persistent ssid_usage (hours_used, total_resets) from the provided hour range.
    - hours_used: accumulate minutes_per_ssid / 60.0
    - total_resets: add resets_this_hour counts
    """
    minutes_per_ssid = compute_ssid_minutes_for_hour(hour_start, hour_end)
    for ssid, minutes in minutes_per_ssid.items():
        entry = ssid_usage.setdefault(ssid, {"hours_used": 0.0, "total_resets": 0})
        entry["hours_used"] = float(entry.get("hours_used", 0.0)) + (minutes / 60.0)

    for ssid, count in resets_this_hour.items():
        entry = ssid_usage.setdefault(ssid, {"hours_used": 0.0, "total_resets": 0})
        entry["total_resets"] = int(entry.get("total_resets", 0)) + int(count)


def ping_host(host="www.google.com", timeout=3):
    """
    Ping a host and return True if successful, False otherwise.
    
    Args:
        host: Hostname or IP address to ping
        timeout: Timeout in seconds
    
    Returns:
        (success, latency_ms)
        - success: True if ping successful, False otherwise
        - latency_ms: round-trip time in milliseconds (int) or None if unavailable
    """
    try:
        # Windows ping command: ping -n 1 -w <timeout_ms> <host>
        # -n 1: send 1 packet
        # -w <timeout_ms>: timeout in milliseconds
        timeout_ms = timeout * 1000
        result = subprocess.run(
            ["ping", "-n", "1", "-w", str(timeout_ms), host],
            capture_output=True,
            text=True,
            timeout=timeout + 2
        )

        success = result.returncode == 0
        latency_ms = None

        if success:
            # Try to parse latency from the ping output
            # Typical Windows line: "    Minimum = 10ms, Maximum = 15ms, Average = 12ms"
            # Or per-reply line: "Reply from ... time=12ms ..."
            # We'll first look for "time=" pattern on reply line(s)
            for line in result.stdout.splitlines():
                if "time=" in line.lower():
                    match = re.search(r"time[=<]\s*([\d]+)ms", line, re.IGNORECASE)
                    if match:
                        latency_ms = int(match.group(1))
                        break

            # Fallback: try to parse "Average = Xms" from statistics section
            if latency_ms is None:
                avg_match = re.search(r"Average\s*=\s*([\d]+)ms", result.stdout, re.IGNORECASE)
                if avg_match:
                    latency_ms = int(avg_match.group(1))

        return success, latency_ms
    except subprocess.TimeoutExpired:
        return False, None
    except Exception as e:
        print(f"Error pinging {host}: {e}")
        return False, None


def ping_burst(host="www.google.com", count=5, timeout=3):
    """Ping `count` times back-to-back. Returns number of successes."""
    successes = 0
    for _ in range(count):
        ok, _lat = ping_host(host, timeout=timeout)
        if ok:
            successes += 1
    return successes


def get_wifi_profile_name():
    """
    Get the currently connected WiFi profile name.
    
    Returns:
        Profile name string or None if not found
    """
    try:
        # Get current WiFi connection info
        result = subprocess.run(
            ["netsh", "wlan", "show", "interfaces"],
            capture_output=True,
            text=True
        )
        
        if result.returncode == 0:
            # Look for SSID in the output
            match = re.search(r'SSID\s+:\s+(.+)', result.stdout)
            if match:
                ssid = match.group(1).strip()
                # Now get the profile name for this SSID
                profile_result = subprocess.run(
                    ["netsh", "wlan", "show", "profiles"],
                    capture_output=True,
                    text=True
                )
                if profile_result.returncode == 0:
                    # Find profile that matches the SSID
                    lines = profile_result.stdout.split('\n')
                    for i, line in enumerate(lines):
                        if ssid in line:
                            # Get the profile name from the previous line or current line
                            profile_match = re.search(r'All User Profile\s+:\s+(.+)', line)
                            if not profile_match and i > 0:
                                profile_match = re.search(r'All User Profile\s+:\s+(.+)', lines[i-1])
                            if profile_match:
                                return profile_match.group(1).strip()
        return None
    except Exception as e:
        print(f"Error getting WiFi profile: {e}")
        return None


def get_wifi_ssid():
    """
    Get the currently connected WiFi SSID.
    
    Returns:
        SSID string or None if not found
    """
    try:
        result = subprocess.run(
            ["netsh", "wlan", "show", "interfaces"],
            capture_output=True,
            text=True
        )
        
        if result.returncode == 0:
            match = re.search(r'SSID\s+:\s+(.+)', result.stdout)
            if match:
                return match.group(1).strip()
        return None
    except Exception as e:
        print(f"Error getting WiFi SSID: {e}")
        return None


def is_wifi_radio_on():
    """
    Return True if the WiFi software radio appears to be on (Windows).

    When WiFi is toggled off in Settings or Action Center, netsh typically reports
    "Software Off" under Radio status. A disabled adapter yields no wireless interface.
    """
    try:
        result = subprocess.run(
            ["netsh", "wlan", "show", "interfaces"],
            capture_output=True,
            text=True,
        )
        stdout = result.stdout or ""
        if re.search(r"there is no wireless interface on the system", stdout, re.IGNORECASE):
            return False
        if re.search(r"Software\s+Off", stdout, re.IGNORECASE):
            return False
        if re.search(r"Hardware\s+Off", stdout, re.IGNORECASE):
            return False
        if re.search(r"^\s*Name\s+:", stdout, re.MULTILINE):
            return True
        return False
    except Exception as e:
        print(f"Error checking WiFi radio state: {e}")
        return True


def list_saved_wifi_profiles():
    """Return a set of saved WiFi profile names from Windows."""
    profiles = set()
    try:
        result = subprocess.run(
            ["netsh", "wlan", "show", "profiles"],
            capture_output=True,
            text=True
        )
        if result.returncode != 0:
            return profiles
        for line in result.stdout.splitlines():
            match = re.search(r"All User Profile\s*:\s*(.+)", line)
            if match:
                profiles.add(match.group(1).strip())
    except Exception as e:
        print(f"Error listing WiFi profiles: {e}")
    return profiles


WLAN_SCAN_WAIT_SEC = 4.0
_wlanapi_configured = False


class _WLAN_GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", wintypes.BYTE * 8),
    ]


class _WLAN_INTERFACE_INFO(ctypes.Structure):
    _fields_ = [
        ("InterfaceGuid", _WLAN_GUID),
        ("strInterfaceDescription", wintypes.WCHAR * 256),
        ("isState", wintypes.DWORD),
    ]


class _WLAN_INTERFACE_INFO_LIST(ctypes.Structure):
    _fields_ = [
        ("dwNumberOfItems", wintypes.DWORD),
        ("dwIndex", wintypes.DWORD),
        ("InterfaceInfo", _WLAN_INTERFACE_INFO * 1),
    ]


_WLAN_INTERFACE_STATE_CONNECTED = 1


def _configure_wlanapi(wlanapi):
    global _wlanapi_configured
    if _wlanapi_configured:
        return
    wlanapi.WlanOpenHandle.argtypes = [
        wintypes.DWORD,
        wintypes.LPVOID,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.HANDLE),
    ]
    wlanapi.WlanOpenHandle.restype = wintypes.DWORD
    wlanapi.WlanEnumInterfaces.argtypes = [
        wintypes.HANDLE,
        wintypes.LPVOID,
        ctypes.POINTER(ctypes.POINTER(_WLAN_INTERFACE_INFO_LIST)),
    ]
    wlanapi.WlanEnumInterfaces.restype = wintypes.DWORD
    wlanapi.WlanScan.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_WLAN_GUID),
        wintypes.LPVOID,
        wintypes.LPVOID,
        wintypes.LPVOID,
    ]
    wlanapi.WlanScan.restype = wintypes.DWORD
    wlanapi.WlanFreeMemory.argtypes = [wintypes.LPVOID]
    wlanapi.WlanFreeMemory.restype = None
    wlanapi.WlanCloseHandle.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
    wlanapi.WlanCloseHandle.restype = wintypes.DWORD
    wlanapi.WlanSetInterface.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_WLAN_GUID),
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.LPVOID,
    ]
    wlanapi.WlanSetInterface.restype = wintypes.DWORD
    _wlanapi_configured = True


class _WLAN_PHY_RADIO_STATE(ctypes.Structure):
    _fields_ = [
        ("dot11SoftwareRadioState", wintypes.DWORD),
        ("dot11HardwareRadioState", wintypes.DWORD),
    ]


_DOT11_RADIO_STATE_ON = 1
_DOT11_RADIO_STATE_OFF = 2
_WLAN_INTF_OPCODE_RADIO_STATE = 8


def _wlan_interface_array(iface_list_ptr):
    count = iface_list_ptr.contents.dwNumberOfItems
    if count == 0:
        return []
    if count == 1:
        return [iface_list_ptr.contents.InterfaceInfo[0]]
    array_type = _WLAN_INTERFACE_INFO * count
    ifaces = ctypes.cast(
        ctypes.byref(iface_list_ptr.contents.InterfaceInfo),
        ctypes.POINTER(array_type),
    ).contents
    return [ifaces[i] for i in range(count)]


def set_wifi_radio_off():
    """Turn the WiFi software radio off (Action Center–equivalent Software Off)."""
    try:
        wlanapi = ctypes.windll.wlanapi
        _configure_wlanapi(wlanapi)
    except OSError as e:
        print(f"Cannot turn WiFi radio off (wlanapi): {e}")
        return False

    negotiated = wintypes.DWORD()
    client_handle = wintypes.HANDLE()
    ret = wlanapi.WlanOpenHandle(
        2, None, ctypes.byref(negotiated), ctypes.byref(client_handle)
    )
    if ret != 0:
        print(f"Turn WiFi radio off failed: WlanOpenHandle error {ret}")
        return False

    iface_list_ptr = None
    try:
        ptr = ctypes.POINTER(_WLAN_INTERFACE_INFO_LIST)()
        ret = wlanapi.WlanEnumInterfaces(client_handle, None, ctypes.byref(ptr))
        if ret != 0:
            print(f"Turn WiFi radio off failed: WlanEnumInterfaces error {ret}")
            return False
        iface_list_ptr = ptr

        ifaces = _wlan_interface_array(iface_list_ptr)
        if not ifaces:
            print("Turn WiFi radio off failed: no wireless interfaces found")
            return False

        radio_state = _WLAN_PHY_RADIO_STATE(
            _DOT11_RADIO_STATE_OFF,
            _DOT11_RADIO_STATE_ON,
        )
        any_ok = False
        for iface in ifaces:
            ret = wlanapi.WlanSetInterface(
                client_handle,
                ctypes.byref(iface.InterfaceGuid),
                _WLAN_INTF_OPCODE_RADIO_STATE,
                ctypes.sizeof(radio_state),
                ctypes.byref(radio_state),
                None,
            )
            if ret == 0:
                any_ok = True
            else:
                print(
                    f"WlanSetInterface (radio off) error {ret} on "
                    f"{iface.strInterfaceDescription}"
                )
        return any_ok
    except Exception as e:
        print(f"Error turning WiFi radio off: {e}")
        return False
    finally:
        if iface_list_ptr is not None:
            wlanapi.WlanFreeMemory(iface_list_ptr)
        wlanapi.WlanCloseHandle(client_handle, None)


def request_wifi_scan(wait_seconds=WLAN_SCAN_WAIT_SEC):
    """
    Request a WiFi rescan via Win32 WlanScan (does not disconnect).
    Updates the cache that `netsh wlan show networks` reads.
    """
    try:
        wlanapi = ctypes.windll.wlanapi
        _configure_wlanapi(wlanapi)
    except OSError as e:
        print(f"WiFi scan unavailable (wlanapi): {e}")
        return False

    negotiated = wintypes.DWORD()
    client_handle = wintypes.HANDLE()
    ret = wlanapi.WlanOpenHandle(
        2, None, ctypes.byref(negotiated), ctypes.byref(client_handle)
    )
    if ret != 0:
        print(f"WiFi scan failed: WlanOpenHandle error {ret}")
        return False

    iface_list_ptr = None
    try:
        ptr = ctypes.POINTER(_WLAN_INTERFACE_INFO_LIST)()
        ret = wlanapi.WlanEnumInterfaces(client_handle, None, ctypes.byref(ptr))
        if ret != 0:
            print(f"WiFi scan failed: WlanEnumInterfaces error {ret}")
            return False
        iface_list_ptr = ptr

        ifaces = _wlan_interface_array(iface_list_ptr)
        if not ifaces:
            print("WiFi scan failed: no wireless interfaces found")
            return False

        chosen = None
        for iface in ifaces:
            if iface.isState == _WLAN_INTERFACE_STATE_CONNECTED:
                chosen = iface
                break
        if chosen is None:
            chosen = ifaces[0]

        ret = wlanapi.WlanScan(
            client_handle,
            ctypes.byref(chosen.InterfaceGuid),
            None,
            None,
            None,
        )
        if ret != 0:
            print(f"WiFi scan failed: WlanScan error {ret}")
            return False

        if wait_seconds > 0:
            time.sleep(wait_seconds)
        return True
    except Exception as e:
        print(f"WiFi scan error: {e}")
        return False
    finally:
        if iface_list_ptr is not None:
            wlanapi.WlanFreeMemory(iface_list_ptr)
        wlanapi.WlanCloseHandle(client_handle, None)


def get_available_wifi_networks(refresh=False, scan_wait_seconds=WLAN_SCAN_WAIT_SEC):
    """
    Get the set of WiFi networks currently broadcasting (available to connect to).

    If refresh is True, calls WlanScan first so the list is not stale cached data.
    """
    if refresh:
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        if request_wifi_scan(wait_seconds=scan_wait_seconds):
            print(f"[{ts}] WiFi network list refreshed (WlanScan)")
        else:
            print(f"[{ts}] WiFi scan failed; using last cached network list")

    available = set()
    try:
        result = subprocess.run(
            ["netsh", "wlan", "show", "networks"],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            return available

        # Parse output for SSID entries
        # Typical line: "SSID 1 : MyNetworkName"
        for line in result.stdout.splitlines():
            match = re.search(r"SSID\s+\d+\s*:\s*(.+)", line)
            if match:
                ssid = match.group(1).strip()
                if ssid:  # Ignore empty SSIDs
                    available.add(ssid)
    except Exception as e:
        print(f"Error listing available WiFi networks: {e}")

    return available


def is_wifi_network_available(ssid, refresh=True):
    """
    Check if a specific WiFi network (SSID) is currently available/broadcasting.
    """
    available = get_available_wifi_networks(refresh=refresh)
    return ssid in available


def connect_to_wifi_profile(profile_name):
    """Attempt to connect to a saved WiFi profile by name."""
    try:
        result = subprocess.run(
            ["netsh", "wlan", "connect", f"name={profile_name}"],
            capture_output=True,
            text=True
        )
        return result.returncode == 0
    except Exception as e:
        print(f"Error connecting to WiFi profile {profile_name}: {e}")
        return False


PING_VERIFY_MIN_SUCCESSES = 3
PING_VERIFY_BURST_COUNT = 5
CONNECT_ESTABLISH_WAIT_SEC = 12
MAX_RESETS_PER_SSID_PER_HOUR = 3


def verify_connection_healthy(host="www.google.com", wait_seconds=CONNECT_ESTABLISH_WAIT_SEC, sleep_before_ping=True):
    """Wait for link, then burst-ping. Returns True if connection looks usable."""
    if sleep_before_ping:
        print(f"\nWaiting {wait_seconds} seconds for connection to establish...")
        time.sleep(wait_seconds)
    successes = ping_burst(host=host, count=PING_VERIFY_BURST_COUNT)
    if successes >= PING_VERIFY_MIN_SUCCESSES:
        print(f"✓ Connection looks healthy ({successes}/{PING_VERIFY_BURST_COUNT} pings succeeded)")
        return True
    print(f"⚠ Connection still looks poor ({successes}/{PING_VERIFY_BURST_COUNT} pings succeeded)")
    return False


def get_ranked_ssid_candidates(ssid_usage, saved_profiles=None, exclude_ssid=None, limit=5):
    """Return saved profile names to try, ranked by prior usage."""
    if saved_profiles is None:
        saved_profiles = list_saved_wifi_profiles()
    ranked = sorted(
        ssid_usage.items(),
        key=lambda kv: (kv[1].get("hours_used", 0.0), kv[1].get("total_resets", 0), kv[0]),
        reverse=True,
    )
    candidates = [ssid for ssid, _v in ranked if ssid in saved_profiles and ssid != exclude_ssid]
    if not candidates:
        candidates = sorted(p for p in saved_profiles if p != exclude_ssid)
    return candidates[:limit]


def try_saved_wifi_profiles(host, ssid_usage, exclude_ssid=None, limit=8):
    """
    Try connecting to ranked saved WiFi profiles until one passes the ping check.
    Only attempts to connect to profiles that have an available WiFi signal.
    Returns (success, connected_profile_name).
    """
    saved_profiles = list_saved_wifi_profiles()
    if not saved_profiles:
        print("No saved WiFi profiles found.")
        return False, None

    candidates = get_ranked_ssid_candidates(ssid_usage, saved_profiles, exclude_ssid, limit)
    if not candidates:
        print("No alternative saved WiFi profiles to try.")
        return False, None

    # Refresh scan, then read currently available WiFi networks
    available_networks = get_available_wifi_networks(refresh=True)
    if not available_networks:
        print("No WiFi networks available (no signal detected).")
        return False, None

    for candidate in candidates:
        # Check if this SSID is currently available before trying to connect
        if candidate not in available_networks:
            print(f"SSID '{candidate}' not available (not broadcasting). Skipping.")
            continue
        
        print(f"Trying SSID/profile: {candidate}")
        if not connect_to_wifi_profile(candidate):
            print("  connect failed")
            continue
        if verify_connection_healthy(host):
            return True, candidate
        print(f"  skipping {candidate} (connection not healthy)")

    return False, None


def ensure_internet_after_wifi_available(host, ssid_usage, context=""):
    """
    Wait for the link, burst-ping to verify internet, then try ranked saved SSIDs if needed.
    Used at script startup and when the WiFi radio is turned back on.
    """
    label = f" ({context})" if context else ""
    print(f"\n{'=' * 50}")
    print(f"Checking internet connectivity{label}...")
    print(f"{'=' * 50}")

    if verify_connection_healthy(host, wait_seconds=0, sleep_before_ping=False):
        return True

    print("\nNo usable internet on current WiFi — trying saved profiles (ranked)...")
    switched, candidate = try_saved_wifi_profiles(host, ssid_usage)
    if switched:
        record_ssid_event(datetime.now(), candidate)
        print(f"✓ Connected with usable internet via: {candidate}")
        play_success_chime()
        return True

    print("Could not establish a healthy connection from saved profiles.")
    return False


def set_wifi_radio_off():
    """Turn the WiFi software radio off. Returns True if it is off afterward."""
    script = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}
$null = [Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime]
$null = [Windows.Devices.Radios.RadioAccessStatus,Windows.System.Devices,ContentType=WindowsRuntime]
$null = [Windows.Devices.Radios.RadioState,Windows.System.Devices,ContentType=WindowsRuntime]
$access = Await ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus])
if ($access -ne 'Allowed') { throw "Radio access denied: $access" }
$radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
$wifi = $radios | Where-Object { $_.Kind -eq 'WiFi' } | Select-Object -First 1
if (-not $wifi) { throw 'No WiFi radio found' }
$result = Await ($wifi.SetStateAsync([Windows.Devices.Radios.RadioState]::Off)) ([Windows.Devices.Radios.RadioAccessStatus])
if ($result -ne 'Allowed') { throw "SetState failed: $result" }
Write-Output 'ok'
"""
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except Exception as e:
        print(f"Error turning WiFi radio off: {e}")
        return False
    if result.returncode == 0 and "ok" in (result.stdout or ""):
        time.sleep(1)
        return True
    detail = (result.stderr or result.stdout or "").strip()
    print(f"Could not turn WiFi radio off: {detail}")
    return False


def note_no_working_ssid(resets_this_hour):
    """
    No saved SSID has a working connection.
    Clear this hour's per-SSID reset counts and turn the WiFi radio off.
    Returns True if the radio was switched off.
    """
    cleared = sorted(ssid for ssid in resets_this_hour if ssid and ssid != "unknown")
    resets_this_hour.clear()
    if cleared:
        print(f"Hourly reset counts cleared for: {', '.join(cleared)}")
    else:
        print("Hourly reset counts cleared.")
    print("No working connection on any saved SSID. Turning WiFi radio off.")
    play_failure_beep()
    if set_wifi_radio_off():
        print(
            "WiFi radio is off. Hourly reset counts stay at zero; "
            "they start fresh when the radio is switched back on."
        )
        return True
    print(
        "Could not turn the WiFi radio off. "
        "SSID switching is paused until the radio is toggled or the hour changes."
    )
    return False


def wlan_disconnect():
    """Disconnect WiFi. Returns True if disconnect command succeeded."""
    print("\nDisconnecting WiFi...")
    try:
        result = subprocess.run(
            ["netsh", "wlan", "disconnect"],
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            print("WiFi disconnected successfully")
            return True
        print(f"Disconnect command output: {result.stdout}")
        print(f"Disconnect command error: {result.stderr}")
        return False
    except Exception as e:
        print(f"Error disconnecting WiFi: {e}")
        return False


def connect_wifi_target(ssid):
    """
    Connect to the given SSID/profile name via netsh (no verification).
    Returns (success, profile_name_used).
    """
    targets = []
    if ssid:
        targets.append(ssid)
        profile_name = get_wifi_profile_name()
        if profile_name and profile_name not in targets:
            targets.append(profile_name)
    else:
        profile_name = get_wifi_profile_name()
        if profile_name:
            targets.append(profile_name)

    for target in targets:
        print(f"Connecting to: {target}")
        if connect_to_wifi_profile(target):
            print(f"WiFi reconnection initiated for: {target}")
            return True, target
        print(f"  connect to {target} failed")

    return False, None


def reconnect_wifi(host="www.google.com", ssid_usage=None, resets_this_hour=None):
    """
    Disconnect and reconnect WiFi. Verifies with a ping burst; does not accept a poor link.
    If the current SSID is still under the hourly reset cap, retries disconnect/reconnect once.
    Otherwise tries ranked saved profiles.

    Returns (success, no_working_ssid).
    no_working_ssid is True when saved SSIDs were tried and none had a usable connection.
    """
    ssid_usage = ssid_usage if ssid_usage is not None else {}
    resets_this_hour = resets_this_hour if resets_this_hour is not None else {}

    print("\n" + "=" * 50)
    print("WiFi Reconnection Attempt")
    print("=" * 50)

    ssid = get_wifi_ssid()
    if not ssid:
        print("Warning: Could not detect current WiFi SSID")
        print("Attempting to disconnect anyway...")
    else:
        print(f"Current WiFi SSID: {ssid}")

    try:
        if not wlan_disconnect():
            return False, False

        print("\nWaiting 2 seconds before reconnecting...")
        time.sleep(2)

        print("Reconnecting WiFi...")
        connected, _profile = connect_wifi_target(ssid)
        if not connected:
            print("Could not connect using current SSID/profile. Trying saved profiles...")
            ok = try_saved_wifi_profiles(host, ssid_usage)[0]
            if ok:
                play_success_chime()
                return True, False
            return False, True

        if verify_connection_healthy(host):
            play_success_chime()
            return True, False

        reset_count = resets_this_hour.get(current_ssid, 0)
        if reset_count < MAX_RESETS_PER_SSID_PER_HOUR:
            print(
                f"\nPoor connection on '{current_ssid}' "
                f"({reset_count}/{MAX_RESETS_PER_SSID_PER_HOUR} resets this hour); "
                "retrying disconnect/reconnect..."
            )
            if not wlan_disconnect():
                pass
            else:
                print("\nWaiting 2 seconds before reconnecting...")
                time.sleep(2)
                same_target = get_wifi_ssid() or ssid or current_ssid
                connected, _profile = connect_wifi_target(same_target)
                if connected and verify_connection_healthy(host, sleep_before_ping=False):
                    play_success_chime()
                    return True, False

        print(
            f"\nPoor connection persists "
            f"({reset_count} resets on '{current_ssid}' this hour); trying other saved SSIDs..."
        )
        ok = try_saved_wifi_profiles(host, ssid_usage, exclude_ssid=current_ssid)[0]
        if ok:
            play_success_chime()
            return True, False
        return False, True

    except Exception as e:
        print(f"Error reconnecting WiFi: {e}")
        play_failure_beep()
        return False, False


def main():
    """
    Main loop: ping www.google.com and reconnect WiFi if:
    - 4 consecutive failures occur, or
    - 7 of the last 10 pings exceed the latency threshold (slow connection).
    """
    global script_start_time

    host = "www.google.com"
    consecutive_failures = 0
    required_failures = 6
    ping_interval = 5  # seconds between pings
    wifi_off_check_interval = 10  # seconds between checks while WiFi radio is off

    # Latency-based reconnect settings
    latency_threshold_ms = 300
    window_size = 20
    slow_threshold_count = 14
    latency_window = deque(maxlen=window_size)  # stores booleans: True if ping > threshold
    
    print("="*50)
    print("Auto Reconnect Script")
    print("="*50)
    print(f"Monitoring: {host}")
    print(f"Reconnect threshold (failures): {required_failures} consecutive failures")
    print(f"Reconnect threshold (latency): {slow_threshold_count} of last {window_size} pings > {latency_threshold_ms} ms")
    print(f"Ping interval: {ping_interval} seconds")
    print("="*50)
    print("\nPress Ctrl+C to stop\n")

    # Initialize script start time and initial SSID (baseline)
    script_start_time = datetime.now()
    initial_ssid = get_wifi_ssid()
    record_ssid_event(script_start_time, initial_ssid)

    # Load SSID usage statistics from previous runs
    ssid_usage = load_ssid_usage_csv()

    # Track resets per SSID within the current hour
    resets_this_hour = {}

    # Ping counter for sampling SSID every N pings
    ping_counter = 0
    ssid_sample_every_pings = 12
    wifi_radio_was_off = False
    ssid_search_paused = False

    def give_up_no_working_ssid():
        nonlocal wifi_radio_was_off, ssid_search_paused, consecutive_failures
        note_no_working_ssid(resets_this_hour)
        consecutive_failures = 0
        latency_window.clear()
        if not is_wifi_radio_on():
            wifi_radio_was_off = True
            ssid_search_paused = False
            return True
        ssid_search_paused = True
        return False

    # Schedule periodic SSID checks on the hour
    hour_start = script_start_time.replace(minute=0, second=0, microsecond=0)
    if script_start_time == hour_start:
        next_ssid_check = hour_start
    else:
        next_ssid_check = hour_start + timedelta(hours=1)

    # Schedule hourly SSID usage finalization on the hour
    current_hour_start, current_hour_end = _hour_window(script_start_time)
    next_hourly_finalize = current_hour_start + timedelta(hours=1)

    if is_wifi_radio_on():
        if not ensure_internet_after_wifi_available(host, ssid_usage, "startup"):
            give_up_no_working_ssid()

    try:
        while True:
            now = datetime.now()

            # Finalize SSID usage once per hour boundary
            if now >= next_hourly_finalize:
                prev_hour_start = next_hourly_finalize - timedelta(hours=1)
                prev_hour_end = prev_hour_start.replace(minute=59, second=59, microsecond=999999)
                finalize_hour_to_ssid_usage(prev_hour_start, prev_hour_end, ssid_usage, resets_this_hour)
                write_ssid_usage_csv(ssid_usage)
                resets_this_hour = {}
                ssid_search_paused = False
                next_hourly_finalize = next_hourly_finalize + timedelta(hours=1)

            # Periodic SSID check each hour
            checked_ssid_display = None
            if now >= next_ssid_check:
                ssid_now = get_wifi_ssid()
                checked_ssid_display = ssid_now or current_ssid or "unknown"
                if ssid_now and ssid_now != current_ssid:
                    record_ssid_event(now, ssid_now)
                next_ssid_check = next_ssid_check + timedelta(hours=1)

            # SSID sampling every N pings (only record if it changed)
            ping_counter += 1
            if ping_counter % ssid_sample_every_pings == 0:
                ssid_now = get_wifi_ssid()
                checked_ssid_display = ssid_now or current_ssid or "unknown"
                if ssid_now and ssid_now != current_ssid:
                    record_ssid_event(now, ssid_now)

            ssid_suffix = f" [{checked_ssid_display}]" if checked_ssid_display else ""

            if not is_wifi_radio_on():
                if not wifi_radio_was_off:
                    print(
                        f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] "
                        "WiFi radio is off — skipping pings until it is turned back on"
                    )
                    wifi_radio_was_off = True
                    consecutive_failures = 0
                    latency_window.clear()
                time.sleep(wifi_off_check_interval)
                continue

            if wifi_radio_was_off:
                print(
                    f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] "
                    "WiFi radio is on — resuming monitoring"
                )
                wifi_radio_was_off = False
                ssid_search_paused = False
                consecutive_failures = 0
                latency_window.clear()
                resets_this_hour.clear()
                if not ensure_internet_after_wifi_available(
                    host, ssid_usage, "WiFi radio restored"
                ):
                    give_up_no_working_ssid()
                    continue

            # Ping the host
            success, latency_ms = ping_host(host)

            # Track latency only for successful pings where we have a measurement
            if success and latency_ms is not None:
                is_slow = latency_ms > latency_threshold_ms
                latency_window.append(is_slow)
                record_latency(latency_ms)
            elif success:
                # Successful ping but no latency parsed; treat as not-slow to avoid false triggers
                is_slow = False
                latency_window.append(False)
            else:
                # On failures we still want to track that the connection is bad.
                # Treat failures as "slow" for the purpose of latency window, so
                # intermittent failures don't hide poor connectivity.
                is_slow = True
                latency_window.append(True)

            reset_reason = None

            if success:
                if consecutive_failures > 0:
                    if latency_ms is not None:
                        print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] ✓ Ping ({latency_ms} ms) (recovered from {consecutive_failures} failures){ssid_suffix}")
                    else:
                        print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] ✓ Ping (recovered from {consecutive_failures} failures){ssid_suffix}")
                else:
                    if latency_ms is not None:
                        print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] ✓ Ping ({latency_ms} ms){ssid_suffix}")
                    else:
                        print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] ✓ Ping{ssid_suffix}")
                consecutive_failures = 0
                if ssid_search_paused:
                    print("Connection is back — SSID switching is active again")
                    ssid_search_paused = False
            else:
                consecutive_failures += 1
                print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] ✗ Failed ({consecutive_failures}/{required_failures} consecutive_failures){ssid_suffix}")
                
                # If we've reached the threshold, reconnect WiFi
                if consecutive_failures >= required_failures and not ssid_search_paused:
                    print(f"\n⚠ {consecutive_failures} consecutive failures!")
                    _ok, no_working_ssid = reconnect_wifi(host, ssid_usage, resets_this_hour)
                    record_reset()
                    if no_working_ssid:
                        give_up_no_working_ssid()
                        continue
                    # Record new SSID from this point forward
                    record_ssid_event(datetime.now(), get_wifi_ssid())
                    resets_this_hour[current_ssid] = resets_this_hour.get(current_ssid, 0) + 1
                    ssid_usage.setdefault(current_ssid, {"hours_used": 0.0, "total_resets": 0})
                    ssid_usage[current_ssid]["total_resets"] = int(ssid_usage[current_ssid].get("total_resets", 0)) + 1
                    write_ssid_usage_csv(ssid_usage)
                    reset_reason = "failures"
                    consecutive_failures = 0  # Reset counter after reconnection attempt
                    latency_window.clear()
                    print("\n" + "="*50)
                    print("Resuming monitoring...")
                    print("="*50 + "\n")

            # Check latency-based reconnect condition (7 of last 10 pings slow)
            if len(latency_window) == window_size:
                slow_count = sum(1 for is_slow_entry in latency_window if is_slow_entry)
                if slow_count >= slow_threshold_count and not ssid_search_paused:
                    print(f"\n⚠ Slow connection: {slow_count} of last {window_size} pings exceeded {latency_threshold_ms} ms")
                    _ok, no_working_ssid = reconnect_wifi(host, ssid_usage, resets_this_hour)
                    record_reset()
                    if no_working_ssid:
                        give_up_no_working_ssid()
                        continue
                    # Record new SSID from this point forward
                    record_ssid_event(datetime.now(), get_wifi_ssid())
                    resets_this_hour[current_ssid] = resets_this_hour.get(current_ssid, 0) + 1
                    ssid_usage.setdefault(current_ssid, {"hours_used": 0.0, "total_resets": 0})
                    ssid_usage[current_ssid]["total_resets"] = int(ssid_usage[current_ssid].get("total_resets", 0)) + 1
                    write_ssid_usage_csv(ssid_usage)
                    reset_reason = "latency"
                    consecutive_failures = 0
                    latency_window.clear()
                    print("\n" + "="*50)
                    print("Resuming monitoring...")
                    print("="*50 + "\n")

            # If we've reset the current SSID 3 times within this hour, try top SSIDs once.
            # A failed search is "no solution": radio off and hourly counts cleared, not another loop.
            hour_key = _current_hour_key()
            current_ssid_resets = resets_this_hour.get(current_ssid, 0)
            if not ssid_search_paused and current_ssid_resets >= MAX_RESETS_PER_SSID_PER_HOUR:
                print(
                    f"\n⚠ SSID '{current_ssid}' has been reset {current_ssid_resets} times this hour "
                    f"({hour_key.strftime('%Y-%m-%d %H:00')}). Trying top SSIDs..."
                )

                switched, candidate = try_saved_wifi_profiles(
                    host, ssid_usage, exclude_ssid=current_ssid
                )
                if switched:
                    exhausted = current_ssid
                    record_ssid_event(datetime.now(), candidate)
                    consecutive_failures = 0
                    latency_window.clear()
                    print(f"✓ Switched to {candidate}")
                    play_success_chime()
                    resets_this_hour[exhausted] = 0
                    resets_this_hour[candidate] = 0
                else:
                    print("Saved SSIDs were tried and none has a working connection.")
                    give_up_no_working_ssid()
                    continue

            # Wait before next ping
            time.sleep(ping_interval)
            
    except KeyboardInterrupt:
        print("\n\nScript stopped by user.")
        print_last_hours_summary(max_hours=4)
        sys.exit(0)
    except Exception as e:
        print(f"\nUnexpected error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()



