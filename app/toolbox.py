"""Conservative Windows toolbox helpers for PC health and repair workflows.

The functions in this module are intentionally named, narrow operations. There
is no arbitrary shell execution surface here; assistant actions and UI buttons
call these helpers through fixed code paths.
"""
from __future__ import annotations

import json
import os
import platform
import socket
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import psutil

from app import system_info as sysinfo


PROJECT_ROOT = Path(__file__).resolve().parent.parent
REPORTS_DIR = PROJECT_ROOT / "reports"


@dataclass
class ToolResult:
    success: bool
    title: str
    summary: str
    details: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def is_windows():
    return platform.system().lower() == "windows"


def windows_only_result(title):
    return ToolResult(
        False,
        title,
        "This tool is available only on Windows.",
        errors=["Unsupported platform"],
    )


def _startupinfo():
    if not is_windows():
        return None, 0
    try:
        info = subprocess.STARTUPINFO()
        info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        return info, subprocess.CREATE_NO_WINDOW
    except Exception:
        return None, 0


def _run_command(args, timeout=30):
    startupinfo, creationflags = _startupinfo()
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
            startupinfo=startupinfo,
            creationflags=creationflags,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except Exception as exc:
        return -1, "", str(exc)


def _run_powershell(command, timeout=30):
    if not is_windows():
        return -1, "", "Windows PowerShell is not available on this platform."
    return _run_command(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            command,
        ],
        timeout=timeout,
    )


def _run_json_powershell(command, timeout=30):
    code, stdout, stderr = _run_powershell(command, timeout=timeout)
    if code != 0:
        return None, stderr or stdout or f"PowerShell exited with code {code}."
    if not stdout:
        return None, ""
    try:
        return json.loads(stdout), ""
    except json.JSONDecodeError as exc:
        return None, f"Could not parse PowerShell JSON: {exc}"


def _as_list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def check_windows_updates():
    title = "Windows Update"
    if not is_windows():
        return windows_only_result(title)

    pending_data, pending_error = _run_json_powershell(
        "$session = New-Object -ComObject Microsoft.Update.Session; "
        "$searcher = $session.CreateUpdateSearcher(); "
        "$result = $searcher.Search('IsInstalled=0 and Type=''Software'''); "
        "[pscustomobject]@{Pending=$result.Updates.Count} | ConvertTo-Json -Compress",
        timeout=45,
    )
    hotfix_data, hotfix_error = _run_json_powershell(
        "Get-HotFix | Sort-Object InstalledOn -Descending | Select-Object -First 1 "
        "HotFixID,InstalledOn,Description | ConvertTo-Json -Compress",
        timeout=30,
    )
    reboot_data, reboot_error = _run_json_powershell(
        "$paths = @("
        "'HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Component Based Servicing\\RebootPending',"
        "'HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\WindowsUpdate\\Auto Update\\RebootRequired'"
        "); "
        "[pscustomobject]@{RebootPending=($paths | Where-Object { Test-Path $_ } | Measure-Object).Count -gt 0} "
        "| ConvertTo-Json -Compress",
        timeout=10,
    )

    details = []
    errors = [err for err in (pending_error, hotfix_error, reboot_error) if err]
    pending = pending_data.get("Pending") if isinstance(pending_data, dict) else None
    reboot = reboot_data.get("RebootPending") if isinstance(reboot_data, dict) else None
    if pending is not None:
        details.append(f"Pending software updates: {pending}")
    if reboot is not None:
        details.append(f"Reboot pending: {'yes' if reboot else 'no'}")
    if isinstance(hotfix_data, dict) and hotfix_data.get("HotFixID"):
        installed_on = str(hotfix_data.get("InstalledOn", "")).split("T", 1)[0]
        details.append(f"Last installed hotfix: {hotfix_data['HotFixID']} {installed_on}".strip())

    if not details:
        return ToolResult(False, title, "Could not read Windows Update status.", errors=errors)
    summary = "Windows Update status checked."
    if pending:
        summary = f"{pending} pending update(s) found."
    elif reboot:
        summary = "No pending update count found, but a reboot appears pending."
    return ToolResult(not errors, title, summary, details, errors)


def check_disk_health():
    title = "Disk Health"
    if not is_windows():
        return windows_only_result(title)
    data, error = _run_json_powershell(
        "Get-PhysicalDisk | Select-Object FriendlyName,MediaType,HealthStatus,OperationalStatus,Size "
        "| ConvertTo-Json -Compress",
        timeout=30,
    )
    disks = _as_list(data)
    if not disks:
        return ToolResult(False, title, "No physical disk health data was returned.", errors=[error] if error else [])
    details = []
    warnings = 0
    for disk in disks:
        status = str(disk.get("HealthStatus", "Unknown"))
        operational = disk.get("OperationalStatus", "")
        size = sysinfo.format_bytes(disk.get("Size") or 0)
        details.append(
            f"{disk.get('FriendlyName', 'Disk')}: {status}, {operational}, "
            f"{disk.get('MediaType', 'Unknown media')}, {size}"
        )
        if status.lower() not in {"healthy", "ok"}:
            warnings += 1
    summary = "All reported disks look healthy." if warnings == 0 else f"{warnings} disk(s) need attention."
    return ToolResult(warnings == 0 and not error, title, summary, details, [error] if error else [])


def scan_event_log_errors(hours=24, max_events=12):
    title = "Event Log Errors"
    if not is_windows():
        return windows_only_result(title)
    hours = max(1, min(int(hours), 168))
    max_events = max(1, min(int(max_events), 50))
    command = (
        f"$start=(Get-Date).AddHours(-{hours}); "
        "Get-WinEvent -FilterHashtable @{LogName=@('System','Application'); Level=1,2; StartTime=$start} "
        f"-MaxEvents {max_events} | Select-Object TimeCreated,LogName,ProviderName,Id,LevelDisplayName,Message "
        "| ConvertTo-Json -Compress"
    )
    data, error = _run_json_powershell(command, timeout=45)
    events = _as_list(data)
    if not events:
        summary = f"No critical/error events found in the last {hours} hour(s)."
        return ToolResult(not error, title, summary, errors=[error] if error else [])
    details = []
    for event in events:
        message = str(event.get("Message", "")).replace("\r", " ").replace("\n", " ")
        if len(message) > 140:
            message = message[:137] + "..."
        details.append(
            f"{event.get('TimeCreated', '')} {event.get('LogName', '')} "
            f"{event.get('ProviderName', '')} #{event.get('Id', '')}: {message}"
        )
    return ToolResult(False, title, f"{len(events)} recent critical/error event(s) found.", details, [error] if error else [])


def check_network_health():
    title = "Network Health"
    details = []
    errors = []

    try:
        hostname = socket.gethostname()
        addresses = socket.gethostbyname_ex(hostname)[2]
        details.append(f"Host: {hostname}")
        details.append(f"Local IPs: {', '.join(addresses) if addresses else 'none'}")
    except Exception as exc:
        errors.append(f"Hostname/IP lookup failed: {exc}")

    active_adapters = []
    for name, stats in psutil.net_if_stats().items():
        if stats.isup:
            active_adapters.append(name)
    details.append(f"Active adapters: {', '.join(active_adapters) if active_adapters else 'none'}")

    if is_windows():
        code, stdout, stderr = _run_powershell(
            "Test-Connection -ComputerName 1.1.1.1 -Count 2 -Quiet",
            timeout=15,
        )
        if code == 0:
            details.append(f"Internet ping: {'reachable' if stdout.strip().lower() == 'true' else 'failed'}")
        else:
            errors.append(stderr or "Internet ping failed.")
        data, error = _run_json_powershell(
            "Get-DnsClientServerAddress -AddressFamily IPv4 | "
            "Where-Object {$_.ServerAddresses.Count -gt 0} | "
            "Select-Object InterfaceAlias,ServerAddresses | ConvertTo-Json -Compress",
            timeout=15,
        )
        if error:
            errors.append(error)
        for entry in _as_list(data):
            servers = entry.get("ServerAddresses", [])
            if isinstance(servers, str):
                servers = [servers]
            details.append(f"DNS {entry.get('InterfaceAlias', '')}: {', '.join(servers)}")

    summary = "Network basics look available." if active_adapters and not errors else "Network check found items to review."
    return ToolResult(not errors and bool(active_adapters), title, summary, details, errors)


DNS_PING_HOSTS = frozenset({
    "one.one.one.one",
    "1.1.1.1",
    "dns.google",
    "8.8.8.8",
    "cloudflare.com",
    "microsoft.com",
    "www.microsoft.com",
})

DNS_PROVIDER_SERVERS = {
    "cloudflare": ("1.1.1.1", "1.0.0.1"),
    "google": ("8.8.8.8", "8.8.4.4"),
    "quad9": ("9.9.9.9", "149.112.112.112"),
}


def _ps_quote(value):
    return "'" + str(value or "").replace("'", "''") + "'"


def list_network_adapter_names():
    """Lightweight adapter list for assistant snapshot targeting."""
    adapters = []
    try:
        stats_map = psutil.net_if_stats()
    except Exception:
        return adapters
    for name, stats in stats_map.items():
        adapters.append({"name": name, "is_up": bool(getattr(stats, "isup", False))})
    return adapters


def list_network_adapters():
    title = "Network Adapters"
    adapters = list_network_adapter_names()
    if not adapters:
        return ToolResult(False, title, "No network adapters were found.")
    details = [
        f"{item['name']} ({'up' if item.get('is_up') else 'down'})"
        for item in adapters
    ]
    return ToolResult(True, title, f"{len(adapters)} network adapter(s) found.", details)


def check_dns_resolve(host="one.one.one.one"):
    title = "DNS Resolve"
    key = str(host or "").strip().lower()
    if key not in DNS_PING_HOSTS:
        return ToolResult(
            False,
            title,
            "Host is not on the allowlist.",
            errors=[f"Allowed hosts: {', '.join(sorted(DNS_PING_HOSTS))}"],
        )
    try:
        infos = socket.getaddrinfo(key, None)
        addresses = sorted({item[4][0] for item in infos if item and item[4]})
    except OSError as exc:
        return ToolResult(False, title, f"Could not resolve {key}.", errors=[str(exc)])
    return ToolResult(
        True,
        title,
        f"Resolved {key} to {', '.join(addresses[:4]) or 'no addresses'}.",
        addresses[:8],
    )


def ping_host(host="one.one.one.one", count=2):
    title = "Ping Host"
    key = str(host or "").strip().lower()
    if key not in DNS_PING_HOSTS:
        return ToolResult(
            False,
            title,
            "Host is not on the allowlist.",
            errors=[f"Allowed hosts: {', '.join(sorted(DNS_PING_HOSTS))}"],
        )
    count = max(1, min(int(count or 2), 4))
    if is_windows():
        code, stdout, stderr = _run_command(["ping", "-n", str(count), key], timeout=20)
    else:
        code, stdout, stderr = _run_command(["ping", "-c", str(count), key], timeout=20)
    success = code == 0
    details = [line for line in (stdout or "").splitlines() if line.strip()][:8]
    return ToolResult(
        success,
        title,
        f"Ping {key} {'succeeded' if success else 'failed'}.",
        details,
        [stderr] if stderr and not success else [],
    )


def check_default_gateway():
    title = "Default Gateway"
    details = []
    errors = []
    try:
        gateway_map = psutil.net_if_stats()
        active = [name for name, stats in gateway_map.items() if stats.isup]
        details.append(f"Active adapters: {', '.join(active) if active else 'none'}")
    except Exception as exc:
        errors.append(f"Adapter status failed: {exc}")
    if is_windows():
        data, error = _run_json_powershell(
            "Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue | "
            "Select-Object -First 3 InterfaceAlias,NextHop,RouteMetric | ConvertTo-Json -Compress",
            timeout=15,
        )
        if error:
            errors.append(error)
        for entry in _as_list(data):
            details.append(
                f"Gateway {entry.get('InterfaceAlias', '')}: {entry.get('NextHop', '')} "
                f"(metric {entry.get('RouteMetric', '?')})"
            )
    summary = "Default gateway details collected." if details and not errors else "Gateway check needs review."
    return ToolResult(bool(details) and not errors, title, summary, details, errors)


def show_wifi_status():
    title = "Wi-Fi Status"
    if not is_windows():
        return windows_only_result(title)
    code, stdout, stderr = _run_command(["netsh", "wlan", "show", "interfaces"], timeout=15)
    if code != 0:
        return ToolResult(False, title, "Could not read Wi-Fi status.", errors=[stderr or stdout])
    details = []
    for line in (stdout or "").splitlines():
        stripped = line.strip()
        lowered = stripped.lower()
        if lowered.startswith(("ssid", "state", "signal", "radio", "profile", "name")):
            # Never capture keys/security material beyond SSID/state/signal.
            if "key content" in lowered or "password" in lowered:
                continue
            details.append(stripped)
    if not details:
        details = [line.strip() for line in (stdout or "").splitlines() if line.strip()][:8]
    return ToolResult(True, title, "Wi-Fi status collected.", details[:12])


def get_recycle_bin_size():
    title = "Recycle Bin Size"
    try:
        size = sysinfo._recycle_bin_size()
    except Exception as exc:
        return ToolResult(False, title, "Could not read Recycle Bin size.", errors=[str(exc)])
    return ToolResult(True, title, f"Recycle Bin is using {sysinfo.format_bytes(size)}.", [sysinfo.format_bytes(size)])


def empty_recycle_bin():
    title = "Empty Recycle Bin"
    if not is_windows():
        return windows_only_result(title)
    ok = sysinfo._run_powershell_command("Clear-RecycleBin -Force -ErrorAction SilentlyContinue")
    if ok:
        return ToolResult(True, title, "Recycle Bin emptied.")
    return ToolResult(False, title, "Could not empty the Recycle Bin.")


def clean_cleanup_categories_by_keys(category_keys):
    title = "Clean Categories"
    wanted = {str(key) for key in (category_keys or []) if str(key).strip()}
    if not wanted:
        return ToolResult(False, title, "No cleanup categories were selected.")
    try:
        scanned = sysinfo.scan_cleanup_targets()
    except Exception as exc:
        return ToolResult(False, title, "Cleanup scan failed.", errors=[str(exc)])
    categories = [cat for cat in scanned if cat.key in wanted]
    if not categories:
        return ToolResult(False, title, "No matching scanned cleanup categories were found.")
    bytes_freed, errors = sysinfo.delete_cleanup_items(categories)
    return ToolResult(
        not errors,
        title,
        f"Freed {sysinfo.format_bytes(bytes_freed)}.",
        [f"{cat.label}: {sysinfo.format_bytes(cat.size_bytes)}" for cat in categories],
        errors,
    )


def check_system_uptime():
    title = "System Uptime"
    try:
        boot = datetime.fromtimestamp(psutil.boot_time())
        uptime = datetime.now() - boot
        hours = int(uptime.total_seconds() // 3600)
        minutes = int((uptime.total_seconds() % 3600) // 60)
        details = [f"Boot time: {boot.isoformat(sep=' ', timespec='seconds')}", f"Uptime: {hours}h {minutes}m"]
        return ToolResult(True, title, f"PC has been up for {hours}h {minutes}m.", details)
    except Exception as exc:
        return ToolResult(False, title, "Could not read system uptime.", errors=[str(exc)])


def check_memory_pressure():
    title = "Memory Pressure"
    try:
        mem = psutil.virtual_memory()
        swap = psutil.swap_memory()
        details = [
            f"RAM used: {sysinfo.format_bytes(mem.used)} / {sysinfo.format_bytes(mem.total)} ({mem.percent:.0f}%)",
            f"RAM available: {sysinfo.format_bytes(mem.available)}",
            f"Pagefile/swap used: {sysinfo.format_bytes(swap.used)} / {sysinfo.format_bytes(swap.total)} ({swap.percent:.0f}%)",
        ]
        stressed = mem.percent >= 85 or swap.percent >= 70
        summary = "Memory pressure looks high." if stressed else "Memory pressure looks moderate."
        return ToolResult(True, title, summary, details)
    except Exception as exc:
        return ToolResult(False, title, "Could not read memory pressure.", errors=[str(exc)])


def list_installed_gpus():
    title = "Installed GPUs"
    try:
        hardware = sysinfo.get_hardware_info()
        gpus = hardware.get("gpu") or []
    except Exception as exc:
        return ToolResult(False, title, "Could not read GPU information.", errors=[str(exc)])
    names = []
    for item in gpus:
        if isinstance(item, dict):
            name = item.get("Name") or item.get("name")
            if name:
                names.append(str(name))
    if not names:
        return ToolResult(False, title, "No GPU entries were found.")
    return ToolResult(True, title, f"{len(names)} GPU(s) found.", names)


def open_system_tool(tool_key):
    title = "Open System Tool"
    if not is_windows():
        return windows_only_result(title)
    mapping = {
        "task_manager": ["taskmgr.exe"],
        "resource_monitor": ["resmon.exe"],
        "device_manager": ["devmgmt.msc"],
        "services": ["services.msc"],
        "disk_cleanup": ["cleanmgr.exe"],
        "event_viewer": ["eventvwr.msc"],
        "system_information": ["msinfo32.exe"],
        "performance_monitor": ["perfmon.exe"],
        "disk_management": ["diskmgmt.msc"],
    }
    msc_keys = {"device_manager", "services", "event_viewer", "disk_management"}
    key = str(tool_key or "").strip().lower()
    command = mapping.get(key)
    if not command:
        return ToolResult(
            False,
            title,
            "Unsupported system tool.",
            errors=[f"Allowed tools: {', '.join(sorted(mapping))}"],
        )
    try:
        if key in msc_keys:
            os.startfile(command[0])  # noqa: S606 - fixed allowlist only
        else:
            code, _stdout, stderr = _run_command(command, timeout=10)
            if code != 0:
                return ToolResult(False, title, f"Could not open {key}.", errors=[stderr] if stderr else [])
    except OSError as exc:
        return ToolResult(False, title, f"Could not open {key}.", errors=[str(exc)])
    return ToolResult(True, title, f"Opened {key}.", command)


SERVICE_STATUS_KEYS = {
    "spooler": "Spooler",
    "wuauserv": "wuauserv",
    "bits": "BITS",
    "audio": "Audiosrv",
    "audiosrv": "Audiosrv",
    "dhcp": "Dhcp",
    "dnscache": "Dnscache",
    "themes": "Themes",
    "bluetooth": "bthserv",
    "bthserv": "bthserv",
    "defender": "WinDefend",
    "firewall": "mpssvc",
    "schedule": "Schedule",
}


TROUBLESHOOTER_KEYS = {
    "internet": ("NetworkDiagnosticsWeb", "Internet Connections"),
    "network_adapter": ("NetworkDiagnosticsNetworkAdapter", "Network Adapter"),
    "audio": ("AudioPlaybackDiagnostic", "Playing Audio"),
    "printer": ("PrinterDiagnostic", "Printer"),
    "bluetooth": ("BluetoothDiagnostic", "Bluetooth"),
    "windows_update": ("WindowsUpdateDiagnostic", "Windows Update"),
}


def check_disk_free_space():
    title = "Disk Free Space"
    try:
        drives = sysinfo.get_disk_usage()
    except Exception as exc:
        return ToolResult(False, title, "Could not read disk free space.", errors=[str(exc)])
    if not drives:
        return ToolResult(False, title, "No disk volumes were found.")
    details = []
    for drive in drives:
        details.append(
            f"{drive['mountpoint']} {sysinfo.format_bytes(drive['free'])} free of "
            f"{sysinfo.format_bytes(drive['total'])} ({drive['percent']:.0f}% used)"
        )
    low = [d for d in drives if d.get("percent", 0) >= 90]
    summary = (
        f"{len(low)} volume(s) are nearly full."
        if low
        else f"{len(drives)} volume(s) checked."
    )
    return ToolResult(True, title, summary, details)


def list_printers():
    title = "Printers"
    if not is_windows():
        return windows_only_result(title)
    try:
        printers = sysinfo.list_printers()
    except Exception as exc:
        return ToolResult(False, title, "Could not list printers.", errors=[str(exc)])
    if not printers:
        return ToolResult(True, title, "No printers were found.", [])
    details = []
    for item in printers:
        default = " (default)" if item.get("is_default") else ""
        details.append(
            f"{item.get('name', '')}{default} — {item.get('status', '') or 'unknown'} "
            f"[{item.get('port', '')}]"
        )
    return ToolResult(True, title, f"{len(printers)} printer(s) found.", details)


def set_default_printer(printer_name):
    title = "Set Default Printer"
    if not is_windows():
        return windows_only_result(title)
    name = str(printer_name or "").strip()
    if not name:
        return ToolResult(False, title, "No printer was selected.", errors=["Missing printer name"])
    data, error = _run_json_powershell(
        f"Get-Printer -Name {_ps_quote(name)} -ErrorAction SilentlyContinue | "
        "Select-Object -First 1 Name | ConvertTo-Json -Compress",
        timeout=15,
    )
    if error and not data:
        return ToolResult(False, title, "Could not verify the selected printer.", errors=[error])
    if not data:
        return ToolResult(False, title, "No matching printer was found.", errors=[name])
    code, stdout, stderr = _run_powershell(
        f"(New-Object -ComObject WScript.Network).SetDefaultPrinter({_ps_quote(name)})",
        timeout=20,
    )
    success = code == 0
    return ToolResult(
        success,
        title,
        f"Default printer set to {name}." if success else "Could not set the default printer.",
        [stdout] if stdout else [],
        [stderr] if stderr else [],
    )


def open_printer_queue(printer_name):
    title = "Open Printer Queue"
    if not is_windows():
        return windows_only_result(title)
    name = str(printer_name or "").strip()
    if not name:
        return ToolResult(False, title, "No printer was selected.", errors=["Missing printer name"])
    code, stdout, stderr = _run_command(
        ["rundll32.exe", "printui.dll,PrintUIEntry", "/o", "/n", name],
        timeout=15,
    )
    success = code == 0
    return ToolResult(
        success,
        title,
        f"Opened printer queue for {name}." if success else "Could not open the printer queue.",
        [stdout] if stdout else [],
        [stderr] if stderr else [],
    )


def list_usb_devices():
    title = "USB Devices"
    if not is_windows():
        return windows_only_result(title)
    try:
        devices = sysinfo.list_usb_devices()
    except Exception as exc:
        return ToolResult(False, title, "Could not list USB devices.", errors=[str(exc)])
    if not devices:
        return ToolResult(True, title, "No present USB devices were found.", [])
    details = [
        f"{item.get('name', '')} — {item.get('status', '')} ({item.get('class', '')})"
        for item in devices
    ]
    return ToolResult(True, title, f"{len(devices)} USB device(s) found.", details)


def list_running_services():
    title = "Running Services"
    if not is_windows():
        return windows_only_result(title)
    try:
        services = sysinfo.list_windows_services(running_only=True, limit=50)
    except Exception as exc:
        return ToolResult(False, title, "Could not list services.", errors=[str(exc)])
    details = [
        f"{item.get('display_name') or item.get('name')} ({item.get('name')}) — {item.get('state')}"
        for item in services
    ]
    return ToolResult(True, title, f"{len(services)} running service(s) listed.", details)


def list_third_party_services():
    title = "Third-Party Services"
    if not is_windows():
        return windows_only_result(title)
    try:
        services = sysinfo.list_windows_services(
            running_only=True, limit=50, third_party_only=True
        )
    except Exception as exc:
        return ToolResult(False, title, "Could not list third-party services.", errors=[str(exc)])
    details = [
        f"{item.get('display_name') or item.get('name')} ({item.get('name')})"
        for item in services
    ]
    return ToolResult(
        True,
        title,
        f"{len(services)} running third-party service(s) listed.",
        details,
    )


def check_service_status(service_key):
    title = "Service Status"
    if not is_windows():
        return windows_only_result(title)
    key = str(service_key or "").strip().lower()
    service_name = SERVICE_STATUS_KEYS.get(key)
    if not service_name:
        return ToolResult(
            False,
            title,
            "Service key is not on the allowlist.",
            errors=[f"Allowed keys: {', '.join(sorted(set(SERVICE_STATUS_KEYS)))}"],
        )
    try:
        status = sysinfo.get_service_status(service_name)
    except Exception as exc:
        return ToolResult(False, title, "Could not read service status.", errors=[str(exc)])
    if not status:
        return ToolResult(False, title, f"Service {service_name} was not found.")
    details = [
        f"Name: {status.get('name')}",
        f"Display name: {status.get('display_name')}",
        f"Status: {status.get('status')}",
        f"Start type: {status.get('start_type')}",
    ]
    return ToolResult(
        True,
        title,
        f"{status.get('display_name') or status.get('name')} is {status.get('status')}.",
        details,
    )


def list_problem_devices():
    title = "Problem Devices"
    if not is_windows():
        return windows_only_result(title)
    try:
        devices = sysinfo.list_problem_devices()
    except Exception as exc:
        return ToolResult(False, title, "Could not list problem devices.", errors=[str(exc)])
    if not devices:
        return ToolResult(True, title, "No devices with problem status were found.", [])
    details = [
        f"{item.get('name')} — {item.get('status')}"
        + (f" (problem {item.get('problem')})" if item.get("problem") else "")
        for item in devices
    ]
    return ToolResult(True, title, f"{len(devices)} problem device(s) found.", details)


def check_listening_ports():
    title = "Listening Ports"
    try:
        ports = sysinfo.list_listening_ports(limit=25)
    except Exception as exc:
        return ToolResult(False, title, "Could not list listening ports.", errors=[str(exc)])
    if not ports:
        return ToolResult(
            True,
            title,
            "No listening ports were reported (access may be limited).",
            [],
        )
    details = [
        f"{item.get('address')} — PID {item.get('pid')} {item.get('process') or ''}".strip()
        for item in ports
    ]
    return ToolResult(True, title, f"{len(ports)} listening endpoint(s) listed.", details)


def check_bluetooth_status():
    title = "Bluetooth Status"
    if not is_windows():
        return windows_only_result(title)
    try:
        status = sysinfo.get_bluetooth_status()
    except Exception as exc:
        return ToolResult(False, title, "Could not read Bluetooth status.", errors=[str(exc)])
    details = [
        f"Bluetooth service: {status.get('service_status') or 'unknown'} "
        f"(start {status.get('service_start_type') or 'unknown'})",
    ]
    for radio in status.get("radios") or []:
        details.append(f"Radio: {radio.get('name')} — {radio.get('status')}")
    if status.get("present"):
        summary = "Bluetooth hardware/service signals were found."
    else:
        summary = "No Bluetooth adapter or service signals were found."
    return ToolResult(True, title, summary, details)


def check_unexpected_shutdowns(hours=72):
    title = "Unexpected Shutdowns"
    if not is_windows():
        return windows_only_result(title)
    try:
        events = sysinfo.get_unexpected_shutdowns(hours=hours, limit=20)
    except Exception as exc:
        return ToolResult(False, title, "Could not read shutdown events.", errors=[str(exc)])
    if not events:
        return ToolResult(
            True,
            title,
            f"No unexpected shutdown events found in the last {hours} hour(s).",
            [],
        )
    details = [
        f"[{item.get('time')}] Event {item.get('id')}: {item.get('message')}"
        for item in events
    ]
    return ToolResult(
        True,
        title,
        f"{len(events)} unexpected shutdown event(s) in the last {hours} hour(s).",
        details,
    )


def check_component_store_health():
    title = "Component Store Health"
    if not is_windows():
        return windows_only_result(title)
    code, stdout, stderr = _run_command(
        ["DISM.exe", "/Online", "/Cleanup-Image", "/CheckHealth"],
        timeout=120,
    )
    details = [line.strip() for line in (stdout or "").splitlines() if line.strip()]
    errors = [stderr] if stderr else []
    # DISM CheckHealth often returns 0 even when corruption is detected; surface output.
    summary = (
        "Component store health check finished."
        if code == 0
        else "Component store health check reported a problem or needs elevation."
    )
    return ToolResult(code == 0, title, summary, details[:20], errors)


def scan_volume_errors(volume=None):
    title = "Volume Error Scan"
    if not is_windows():
        return windows_only_result(title)
    raw = str(volume or os.environ.get("SystemDrive", "C:")).strip().upper()
    letter = raw.replace("\\", "").replace("/", "").rstrip(":")
    if len(letter) != 1 or not letter.isalpha():
        return ToolResult(
            False,
            title,
            "Volume must be a single drive letter such as C or C:.",
            errors=[f"Requested volume: {volume}"],
        )
    candidate = f"{letter}:"
    allowed = {
        str(item.get("mountpoint", "")).replace("\\", "").replace("/", "").rstrip(":").upper()
        for item in sysinfo.get_disk_usage()
    }
    if letter not in allowed:
        return ToolResult(
            False,
            title,
            "Volume is not on the allowlist of mounted drives.",
            errors=[f"Requested volume: {candidate}"],
        )
    code, stdout, stderr = _run_command(["chkdsk.exe", candidate, "/scan"], timeout=300)
    details = [line.strip() for line in (stdout or "").splitlines() if line.strip()][-20:]
    errors = [stderr] if stderr else []
    success = code == 0
    return ToolResult(
        success,
        title,
        f"Online volume scan finished for {candidate}."
        if success
        else f"Volume scan for {candidate} reported issues or needs elevation.",
        details,
        errors,
    )


def restart_print_spooler():
    title = "Restart Print Spooler"
    if not is_windows():
        return windows_only_result(title)
    code, stdout, stderr = _run_powershell(
        "Restart-Service -Name Spooler -Force -ErrorAction Stop",
        timeout=45,
    )
    success = code == 0
    return ToolResult(
        success,
        title,
        "Print Spooler restarted." if success else "Could not restart the Print Spooler.",
        [stdout] if stdout else [],
        [stderr] if stderr else [],
    )


def start_sfc_scan():
    title = "System File Checker"
    if not is_windows():
        return windows_only_result(title)
    code, stdout, stderr = _run_command(["sfc.exe", "/scannow"], timeout=900)
    details = [line.strip() for line in (stdout or "").splitlines() if line.strip()][-25:]
    errors = [stderr] if stderr else []
    success = code == 0
    return ToolResult(
        success,
        title,
        "System File Checker finished."
        if success
        else "System File Checker failed or needs an elevated session.",
        details,
        errors,
    )


def open_windows_troubleshooter(troubleshooter_key):
    title = "Open Windows Troubleshooter"
    if not is_windows():
        return windows_only_result(title)
    key = str(troubleshooter_key or "").strip().lower()
    entry = TROUBLESHOOTER_KEYS.get(key)
    if not entry:
        return ToolResult(
            False,
            title,
            "Troubleshooter key is not on the allowlist.",
            errors=[f"Allowed keys: {', '.join(sorted(TROUBLESHOOTER_KEYS))}"],
        )
    msdt_id, label = entry
    code, _stdout, stderr = _run_command(["msdt.exe", "-id", msdt_id], timeout=15)
    if code == 0:
        return ToolResult(True, title, f"Opened {label} troubleshooter.", [msdt_id])
    # Fallback for hosts where MSDT is restricted: open the Settings troubleshoot page.
    try:
        os.startfile("ms-settings:troubleshoot")  # noqa: S606 - fixed URI
    except OSError as exc:
        return ToolResult(
            False,
            title,
            f"Could not open {label} troubleshooter.",
            errors=[stderr or str(exc)],
        )
    return ToolResult(
        True,
        title,
        f"Opened Troubleshoot settings (MSDT unavailable for {label}).",
        [msdt_id],
        [stderr] if stderr else [],
    )


def list_saved_layouts():
    title = "Saved Layouts"
    from app import window_layouts

    try:
        layouts = window_layouts.load_layouts()
    except Exception as exc:
        return ToolResult(False, title, "Could not load saved layouts.", errors=[str(exc)])
    if not layouts:
        return ToolResult(True, title, "No saved layouts were found.", [])
    details = [
        f"{item.get('name', 'Untitled')} (id={item.get('id', '')})"
        for item in layouts
    ]
    return ToolResult(True, title, f"{len(layouts)} saved layout(s).", details)


def delete_saved_layout(layout_id):
    title = "Delete Layout"
    from app import window_layouts

    layout_id = str(layout_id or "").strip()
    if not layout_id:
        return ToolResult(False, title, "No layout was selected.", errors=["Missing layout id"])
    try:
        layouts = window_layouts.load_layouts()
        match = next((item for item in layouts if item.get("id") == layout_id), None)
        if not match:
            return ToolResult(False, title, "No matching saved layout was found.")
        remaining = [item for item in layouts if item.get("id") != layout_id]
        window_layouts.save_layouts(remaining)
    except Exception as exc:
        return ToolResult(False, title, "Could not delete the saved layout.", errors=[str(exc)])
    name = match.get("name", "layout")
    return ToolResult(True, title, f"Deleted layout \"{name}\".", [layout_id])


def clear_app_audio_route(pid, process_name=""):
    title = "Clear App Audio Route"
    from app import audio_control

    try:
        result = audio_control.clear_app_output_device(
            process_id=int(pid) if pid else None,
            process_name=process_name or None,
        )
    except Exception as exc:
        return ToolResult(False, title, "Could not clear the app audio route.", errors=[str(exc)])
    return ToolResult(result.success, title, result.message)


def capture_window_layout(name="Assistant Layout"):
    title = "Capture Layout"
    from app import window_layouts

    safe_name = str(name or "Assistant Layout").strip()[:80] or "Assistant Layout"
    try:
        layout = window_layouts.capture_current_layout(safe_name)
        layouts = window_layouts.load_layouts()
        layouts.append(layout)
        window_layouts.save_layouts(layouts)
    except Exception as exc:
        return ToolResult(False, title, "Could not capture the current layout.", errors=[str(exc)])
    layout_id = (layout or {}).get("id", "")
    return ToolResult(
        True,
        title,
        f"Saved layout \"{safe_name}\".",
        [f"id={layout_id}"] if layout_id else [],
    )


def set_default_audio_device(device_id):
    title = "Set Default Audio Device"
    from app import audio_control

    ok, message = audio_control.set_default_output_device(str(device_id or ""))
    return ToolResult(ok, title, message)


def flush_dns_cache():
    title = "Flush DNS Cache"
    if not is_windows():
        return windows_only_result(title)
    code, stdout, stderr = _run_command(["ipconfig", "/flushdns"], timeout=15)
    success = code == 0
    return ToolResult(
        success,
        title,
        "DNS resolver cache flushed." if success else "Could not flush DNS resolver cache.",
        [stdout] if stdout else [],
        [stderr] if stderr else [],
    )


def restart_network_adapter(adapter_name):
    title = "Restart Network Adapter"
    adapter_name = str(adapter_name or "").strip()
    if not adapter_name:
        return ToolResult(False, title, "No network adapter was selected.", errors=["Missing adapter name"])
    if not is_windows():
        return windows_only_result(title)
    safe_name = adapter_name.replace("'", "''")
    code, stdout, stderr = _run_powershell(
        f"Restart-NetAdapter -Name '{safe_name}' -Confirm:$false -ErrorAction Stop",
        timeout=30,
    )
    success = code == 0
    return ToolResult(
        success,
        title,
        f"Restarted network adapter {adapter_name}." if success else f"Could not restart {adapter_name}.",
        [stdout] if stdout else [],
        [stderr] if stderr else [],
    )


def set_dns_provider(adapter_name, provider):
    title = "Set DNS Provider"
    if not is_windows():
        return windows_only_result(title)
    adapter = str(adapter_name or "").strip()
    key = str(provider or "").strip().lower()
    servers = DNS_PROVIDER_SERVERS.get(key)
    if not adapter:
        return ToolResult(False, title, "No network adapter was selected.", errors=["Missing adapter name"])
    if not servers:
        return ToolResult(
            False,
            title,
            "DNS provider is not on the allowlist.",
            errors=[f"Allowed providers: {', '.join(sorted(DNS_PROVIDER_SERVERS))}"],
        )
    server_literal = "@(" + ",".join(_ps_quote(server) for server in servers) + ")"
    code, stdout, stderr = _run_powershell(
        f"Set-DnsClientServerAddress -InterfaceAlias {_ps_quote(adapter)} "
        f"-ServerAddresses {server_literal} -ErrorAction Stop",
        timeout=30,
    )
    success = code == 0
    return ToolResult(
        success,
        title,
        f"Set {adapter} DNS to {key} ({', '.join(servers)})."
        if success
        else f"Could not set DNS for {adapter}.",
        [stdout] if stdout else [],
        [stderr] if stderr else [],
    )


def reset_dns_to_automatic(adapter_name):
    title = "Reset DNS to Automatic"
    if not is_windows():
        return windows_only_result(title)
    adapter = str(adapter_name or "").strip()
    if not adapter:
        return ToolResult(False, title, "No network adapter was selected.", errors=["Missing adapter name"])
    code, stdout, stderr = _run_powershell(
        f"Set-DnsClientServerAddress -InterfaceAlias {_ps_quote(adapter)} "
        "-ResetServerAddresses -ErrorAction Stop",
        timeout=30,
    )
    success = code == 0
    return ToolResult(
        success,
        title,
        f"Reset {adapter} DNS to automatic." if success else f"Could not reset DNS for {adapter}.",
        [stdout] if stdout else [],
        [stderr] if stderr else [],
    )


def fix_internet_basic():
    title = "Basic Internet Repair"
    if not is_windows():
        return windows_only_result(title)
    steps = [
        ("Flush DNS", ["ipconfig", "/flushdns"]),
        ("Flush ARP", ["netsh", "interface", "ip", "delete", "arpcache"]),
        ("Renew IP", ["ipconfig", "/renew"]),
    ]
    details = []
    errors = []
    for label, command in steps:
        code, stdout, stderr = _run_command(command, timeout=45)
        ok = code == 0
        details.append(f"{label}: {'ok' if ok else 'failed'}")
        if stdout:
            lines = [line.strip()[:120] for line in stdout.splitlines() if line.strip()]
            details.extend(lines[:3])
        if stderr and not ok:
            errors.append(f"{label}: {stderr}")
    return ToolResult(
        not errors,
        title,
        "Basic internet repair steps finished." if not errors else "Some internet repair steps failed.",
        details[:16],
        errors,
    )


def check_power_plan():
    title = "Power Plan"
    if not is_windows():
        return windows_only_result(title)
    code, stdout, stderr = _run_command(["powercfg", "/GETACTIVESCHEME"], timeout=10)
    if code != 0:
        return ToolResult(False, title, "Could not read the active power plan.", errors=[stderr or stdout])
    list_code, list_stdout, list_stderr = _run_command(["powercfg", "/LIST"], timeout=10)
    details = [stdout]
    if list_code == 0 and list_stdout:
        details.extend(line.strip() for line in list_stdout.splitlines() if line.strip())
    errors = [list_stderr] if list_code != 0 and list_stderr else []
    return ToolResult(True, title, "Active power plan checked.", details, errors)


def set_power_plan(plan_name):
    title = "Set Power Plan"
    if not is_windows():
        return windows_only_result(title)
    aliases = {
        "balanced": "SCHEME_BALANCED",
        "high_performance": "SCHEME_MIN",
        "high performance": "SCHEME_MIN",
        "power_saver": "SCHEME_MAX",
        "power saver": "SCHEME_MAX",
    }
    key = str(plan_name or "").strip().lower()
    scheme = aliases.get(key)
    if not scheme:
        return ToolResult(False, title, "Unsupported power plan.", errors=[f"Unknown plan: {plan_name}"])
    code, stdout, stderr = _run_command(["powercfg", "/SETACTIVE", scheme], timeout=10)
    success = code == 0
    return ToolResult(
        success,
        title,
        f"Power plan changed to {plan_name}." if success else "Could not change the power plan.",
        [stdout] if stdout else [],
        [stderr] if stderr else [],
    )


def review_startup_impact():
    title = "Startup Impact"
    try:
        items = sysinfo.get_startup_items()
    except Exception as exc:
        return ToolResult(False, title, "Could not read startup items.", errors=[str(exc)])
    details = []
    for item in items:
        command = str(item.get("command", ""))
        lowered = command.lower()
        risk = "Review"
        if any(part in lowered for part in ("onedrive", "teams", "discord", "steam", "updater")):
            risk = "Optional"
        if any(part in lowered for part in ("defender", "security", "driver", "audio", "graphics")):
            risk = "Keep"
        details.append(f"{risk}: {item.get('name', '')} ({item.get('source', '')})")
    summary = f"Reviewed {len(items)} startup item(s)."
    return ToolResult(True, title, summary, details[:50])


def check_windows_security():
    title = "Windows Security"
    if not is_windows():
        return windows_only_result(title)
    data, error = _run_json_powershell(
        "$mp = Get-MpComputerStatus -ErrorAction SilentlyContinue; "
        "$fw = Get-NetFirewallProfile | Select-Object Name,Enabled; "
        "[pscustomobject]@{"
        "AntivirusEnabled=$mp.AntivirusEnabled;"
        "RealTimeProtectionEnabled=$mp.RealTimeProtectionEnabled;"
        "AntispywareEnabled=$mp.AntispywareEnabled;"
        "Firewall=$fw"
        "} | ConvertTo-Json -Depth 4 -Compress",
        timeout=30,
    )
    if not isinstance(data, dict):
        return ToolResult(False, title, "Could not read Windows Security status.", errors=[error] if error else [])
    details = [
        f"Antivirus enabled: {'yes' if data.get('AntivirusEnabled') else 'no'}",
        f"Real-time protection: {'yes' if data.get('RealTimeProtectionEnabled') else 'no'}",
        f"Antispyware enabled: {'yes' if data.get('AntispywareEnabled') else 'no'}",
    ]
    for profile in _as_list(data.get("Firewall")):
        details.append(f"Firewall {profile.get('Name')}: {'on' if profile.get('Enabled') else 'off'}")
    ok = bool(data.get("AntivirusEnabled")) and bool(data.get("RealTimeProtectionEnabled"))
    return ToolResult(ok and not error, title, "Windows Security status checked.", details, [error] if error else [])


def scan_large_files(root=None, min_size_mb=500, limit=25):
    title = "Large Files"
    min_size = max(1, int(min_size_mb)) * 1024 * 1024
    limit = max(1, min(int(limit), 100))
    root_path = Path(root or Path.home())
    try:
        resolved_root = root_path.expanduser().resolve()
    except OSError as exc:
        return ToolResult(False, title, "Could not access scan root.", errors=[str(exc)])
    if not resolved_root.exists() or not resolved_root.is_dir():
        return ToolResult(False, title, "Large-file scan root is not a folder.", errors=[str(resolved_root)])

    found = []
    for current, dirs, files in os.walk(resolved_root, topdown=True, onerror=lambda exc: None):
        dirs[:] = [name for name in dirs if name not in {"venv", ".git", "__pycache__"}]
        for name in files:
            path = Path(current) / name
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if size >= min_size:
                found.append((size, path))
    found.sort(reverse=True, key=lambda item: item[0])
    details = [f"{sysinfo.format_bytes(size)} - {path}" for size, path in found[:limit]]
    summary = f"Found {len(found)} file(s) at least {sysinfo.format_bytes(min_size)}."
    return ToolResult(True, title, summary, details)


def scan_folder_sizes(roots=None, max_entries=40):
    title = "Folder Sizes"
    try:
        entries = sysinfo.scan_folder_size_breakdown(roots=roots, max_entries=max_entries)
    except Exception as exc:
        return ToolResult(False, title, "Could not scan folder sizes.", errors=[str(exc)])
    if not entries:
        return ToolResult(True, title, "No sized folders were found under the default scan roots.")
    details = [
        f"{sysinfo.format_bytes(entry['size_bytes'])} - {entry['path']} ({entry['file_count']} files)"
        for entry in entries
    ]
    total = sum(entry["size_bytes"] for entry in entries)
    return ToolResult(
        True,
        title,
        f"Top {len(entries)} folder(s) total {sysinfo.format_bytes(total)}.",
        details,
    )


def scan_duplicate_files(roots=None, min_size_mb=1, limit_groups=25):
    title = "Duplicate Files"
    try:
        groups = sysinfo.find_duplicate_files(
            roots=roots,
            min_size_mb=min_size_mb,
            limit_groups=limit_groups,
        )
    except Exception as exc:
        return ToolResult(False, title, "Could not scan for duplicate files.", errors=[str(exc)])
    if not groups:
        return ToolResult(True, title, "No duplicate file groups were found.")
    details = []
    for group in groups:
        details.append(
            f"{group['count']} copies × {sysinfo.format_bytes(group['size_bytes'])} "
            f"(hash {group['hash'][:8]}…)"
        )
        details.extend(f"  - {path}" for path in group["paths"][:4])
        if len(group["paths"]) > 4:
            details.append(f"  - …and {len(group['paths']) - 4} more")
    return ToolResult(
        True,
        title,
        f"Found {len(groups)} duplicate group(s). Nothing was deleted.",
        details,
    )


def end_process(pid):
    title = "End Process"
    success, message = sysinfo.terminate_process(pid)
    return ToolResult(success, title, message, errors=[] if success else [message])


def close_app(pid):
    result = end_process(pid)
    return ToolResult(result.success, "Close App", result.summary, result.details, result.errors)


def restart_app(pid, executable_path):
    title = "Restart App"
    close_result = close_app(pid)
    if not close_result.success:
        return ToolResult(False, title, "Could not close the app before restart.", close_result.details, close_result.errors)
    exe = Path(str(executable_path or "")).expanduser()
    try:
        resolved = exe.resolve()
    except OSError as exc:
        return ToolResult(False, title, "App executable path could not be resolved.", errors=[str(exc)])
    if not resolved.is_file() or resolved.suffix.lower() != ".exe":
        return ToolResult(False, title, "App executable path is not a valid .exe file.", errors=[str(resolved)])
    try:
        subprocess.Popen([str(resolved)], close_fds=True)
    except OSError as exc:
        return ToolResult(False, title, "App was closed but could not be relaunched.", errors=[str(exc)])
    return ToolResult(True, title, f"Restarted {resolved.name}.", [str(resolved)])


def set_startup_item_enabled(name, source, enabled, command=""):
    title = "Startup Item"
    success, message = sysinfo.set_startup_item_enabled(name, source, enabled, command=command)
    return ToolResult(success, title, message, errors=[] if success else [message])


def disable_startup_app(name, source, command=""):
    result = set_startup_item_enabled(name, source, False, command=command)
    return ToolResult(result.success, "Disable Startup App", result.summary, result.details, result.errors)


def renew_ip_address():
    title = "Renew IP Address"
    if not is_windows():
        return windows_only_result(title)
    release_code, release_out, release_err = _run_command(["ipconfig", "/release"], timeout=45)
    renew_code, renew_out, renew_err = _run_command(["ipconfig", "/renew"], timeout=60)
    details = [line for line in (release_out, renew_out) if line]
    errors = [line for line in (release_err, renew_err) if line]
    success = renew_code == 0
    if release_code != 0 and renew_code == 0:
        # Some adapters fail release but still renew successfully.
        success = True
    return ToolResult(
        success,
        title,
        "IP address renewed." if success else "Could not renew the IP address.",
        details,
        errors,
    )


def reset_winsock():
    title = "Reset Winsock"
    if not is_windows():
        return windows_only_result(title)
    code, stdout, stderr = _run_command(["netsh", "winsock", "reset"], timeout=45)
    success = code == 0
    details = [line for line in (stdout,) if line]
    details.append("A reboot may be required for Winsock reset to finish applying.")
    return ToolResult(
        success,
        title,
        "Winsock catalog reset requested." if success else "Could not reset Winsock.",
        details,
        [stderr] if stderr else [],
    )


def check_pending_reboot():
    title = "Pending Reboot"
    if not is_windows():
        return windows_only_result(title)
    data, error = _run_json_powershell(
        "$paths = @("
        "'HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Component Based Servicing\\RebootPending',"
        "'HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\WindowsUpdate\\Auto Update\\RebootRequired',"
        "'HKLM:\\SYSTEM\\CurrentControlSet\\Control\\Session Manager\\PendingFileRenameOperations'"
        "); "
        "$hits = @(); "
        "foreach ($p in $paths) { if (Test-Path $p) { $hits += $p } }; "
        "[pscustomobject]@{RebootPending=($hits.Count -gt 0); Paths=$hits} | ConvertTo-Json -Compress",
        timeout=15,
    )
    if not isinstance(data, dict):
        return ToolResult(False, title, "Could not check pending reboot state.", errors=[error] if error else [])
    pending = bool(data.get("RebootPending"))
    details = []
    for path in _as_list(data.get("Paths")):
        details.append(f"Signal: {path}")
    summary = "A reboot appears pending." if pending else "No reboot-pending signals were found."
    return ToolResult(not error, title, summary, details, [error] if error else [])


def check_battery_report():
    title = "Battery Report"
    if not is_windows():
        return windows_only_result(title)
    data, error = _run_json_powershell(
        "$battery = Get-CimInstance -ClassName Win32_Battery -ErrorAction SilentlyContinue; "
        "if (-not $battery) { [pscustomobject]@{Present=$false} | ConvertTo-Json -Compress; return }; "
        "$bat = if ($battery -is [array]) { $battery[0] } else { $battery }; "
        "[pscustomobject]@{"
        "Present=$true;"
        "Name=$bat.Name;"
        "Status=$bat.Status;"
        "EstimatedChargeRemaining=$bat.EstimatedChargeRemaining;"
        "BatteryStatus=$bat.BatteryStatus;"
        "DesignCapacity=$bat.DesignCapacity;"
        "FullChargedCapacity=$bat.FullChargedCapacity"
        "} | ConvertTo-Json -Compress",
        timeout=20,
    )
    if not isinstance(data, dict):
        return ToolResult(False, title, "Could not read battery information.", errors=[error] if error else [])
    if not data.get("Present"):
        return ToolResult(True, title, "No battery was detected (desktop or battery class unavailable).")
    details = [
        f"Name: {data.get('Name') or 'Battery'}",
        f"Status: {data.get('Status') or 'Unknown'}",
        f"Charge remaining: {data.get('EstimatedChargeRemaining', '?')}%",
    ]
    design = data.get("DesignCapacity")
    full = data.get("FullChargedCapacity")
    if design and full:
        try:
            health = (float(full) / float(design)) * 100.0
            details.append(f"Capacity health estimate: {health:.0f}% ({full} / {design})")
        except (TypeError, ValueError, ZeroDivisionError):
            pass
    return ToolResult(not error, title, "Battery status checked.", details, [error] if error else [])


def restart_explorer():
    title = "Restart Explorer"
    if not is_windows():
        return windows_only_result(title)
    kill_code, kill_out, kill_err = _run_command(["taskkill", "/F", "/IM", "explorer.exe"], timeout=20)
    start_code, start_out, start_err = _run_command(
        ["cmd.exe", "/c", "start", "", "explorer.exe"],
        timeout=20,
    )
    details = [line for line in (kill_out, start_out) if line]
    errors = [line for line in (kill_err, start_err) if line]
    # taskkill returns non-zero when Explorer was not running; still try to start it.
    success = start_code == 0
    return ToolResult(
        success,
        title,
        "Windows Explorer restart requested." if success else "Could not restart Windows Explorer.",
        details,
        errors,
    )


_SETTINGS_PAGES = {
    "display": "ms-settings:display",
    "network": "ms-settings:network",
    "windows_update": "ms-settings:windowsupdate",
    "apps": "ms-settings:appsfeatures",
    "sound": "ms-settings:sound",
    "storage": "ms-settings:storagesense",
    "power": "ms-settings:powersleep",
    "privacy": "ms-settings:privacy",
    "troubleshoot": "ms-settings:troubleshoot",
    "about": "ms-settings:about",
    "bluetooth": "ms-settings:bluetooth",
    "accounts": "ms-settings:accounts",
    "personalization": "ms-settings:personalization",
    "gaming": "ms-settings:gaming-gamebar",
    "windows_security": "ms-settings:windowsdefender",
    "date_time": "ms-settings:dateandtime",
    "wifi": "ms-settings:network-wifi",
    "proxy": "ms-settings:network-proxy",
    "network_reset": "ms-settings:network-status",
    "app_settings": "ms-settings:appsfeatures",
    "startup_apps": "ms-settings:startupapps",
    "night_light": "ms-settings:nightlight",
}


def open_windows_settings(page):
    title = "Open Settings"
    if not is_windows():
        return windows_only_result(title)
    key = str(page or "").strip().lower()
    uri = _SETTINGS_PAGES.get(key)
    if not uri:
        return ToolResult(
            False,
            title,
            "Unsupported Settings page.",
            errors=[f"Allowed pages: {', '.join(sorted(_SETTINGS_PAGES))}"],
        )
    try:
        os.startfile(uri)  # noqa: S606 - fixed ms-settings allowlist only
    except OSError as exc:
        return ToolResult(False, title, "Could not open Windows Settings.", errors=[str(exc)])
    return ToolResult(True, title, f"Opened Windows Settings ({key}).", [uri])


def _known_folders():
    local = os.environ.get("LOCALAPPDATA", "")
    appdata = os.environ.get("APPDATA", "")
    home = Path.home()
    return {
        "temp": os.environ.get("TEMP") or os.environ.get("TMP") or "",
        "downloads": str(home / "Downloads"),
        "desktop": str(home / "Desktop"),
        "documents": str(home / "Documents"),
        "pictures": str(home / "Pictures"),
        "startup": os.path.join(appdata, r"Microsoft\Windows\Start Menu\Programs\Startup"),
        "local_appdata": local,
        "recycle_bin": "shell:RecycleBinFolder",
    }


def open_known_folder(folder_key):
    title = "Open Folder"
    key = str(folder_key or "").strip().lower()
    folders = _known_folders()
    target = folders.get(key)
    if not target:
        return ToolResult(
            False,
            title,
            "Unsupported folder.",
            errors=[f"Allowed folders: {', '.join(sorted(folders))}"],
        )
    if key != "recycle_bin" and not os.path.isdir(target):
        return ToolResult(False, title, "That folder does not exist on this PC.", errors=[target])
    try:
        if key == "recycle_bin":
            if not is_windows():
                return windows_only_result(title)
            code, _stdout, stderr = _run_command(["explorer.exe", "shell:RecycleBinFolder"], timeout=15)
            if code != 0:
                return ToolResult(False, title, "Could not open Recycle Bin.", errors=[stderr] if stderr else [])
        else:
            os.startfile(target)  # noqa: S606 - fixed known-folder allowlist only
    except OSError as exc:
        return ToolResult(False, title, "Could not open the folder.", errors=[str(exc)])
    return ToolResult(True, title, f"Opened {key}.", [target])


def create_restore_point(description="PC Fix restore point"):
    title = "Create Restore Point"
    if not is_windows():
        return windows_only_result(title)
    safe_description = str(description or "PC Fix restore point").replace("'", "''")[:80]
    code, stdout, stderr = _run_powershell(
        f"Checkpoint-Computer -Description '{safe_description}' -RestorePointType MODIFY_SETTINGS -ErrorAction Stop",
        timeout=60,
    )
    success = code == 0
    return ToolResult(
        success,
        title,
        "Restore point created." if success else "Could not create a restore point.",
        [stdout] if stdout else [],
        [stderr] if stderr else [],
    )


def export_pc_report(path=None):
    title = "Export PC Report"
    target = Path(path) if path else REPORTS_DIR / f"pc_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        snapshot = []
        cpu = sysinfo.get_cpu_stats()
        mem = sysinfo.get_memory_stats()
        disks = sysinfo.get_disk_usage()
        snapshot.append("PC Fix Diagnostic Report")
        snapshot.append(f"Generated: {datetime.now().isoformat(timespec='seconds')}")
        snapshot.append("")
        snapshot.append(f"CPU: {cpu.get('percent', 0):.0f}%")
        snapshot.append(
            f"Memory: {sysinfo.format_bytes(mem.get('used', 0))} / "
            f"{sysinfo.format_bytes(mem.get('total', 0))} ({mem.get('percent', 0):.0f}%)"
        )
        snapshot.append("")
        snapshot.append("Disks:")
        for disk in disks:
            snapshot.append(
                f"- {disk['mountpoint']} {sysinfo.format_bytes(disk['free'])} free "
                f"of {sysinfo.format_bytes(disk['total'])} ({disk['percent']:.0f}% used)"
            )
        snapshot.append("")
        snapshot.append("Startup Review:")
        for line in review_startup_impact().details[:20]:
            snapshot.append(f"- {line}")
        target.write_text("\n".join(snapshot), encoding="utf-8")
    except Exception as exc:
        return ToolResult(False, title, "Could not export the PC report.", errors=[str(exc)])
    return ToolResult(True, title, f"Report exported to {target}.", [str(target)])


def _downloads_files_older_than(days_old, limit=500):
    days = max(7, min(int(days_old or 30), 3650))
    downloads = (Path.home() / "Downloads").expanduser().resolve()
    if not downloads.is_dir():
        return days, downloads, []
    cutoff = datetime.now().timestamp() - (days * 86400)
    matches = []
    for path in downloads.rglob("*"):
        if len(matches) >= limit:
            break
        try:
            if path.is_file() and path.stat().st_mtime < cutoff:
                matches.append(path)
        except OSError:
            continue
    return days, downloads, matches


def create_cleanup_report(days_old=30):
    title = "Cleanup Report"
    try:
        REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        days, downloads, old_files = _downloads_files_older_than(days_old)
        categories = sysinfo.scan_cleanup_targets()
        target = REPORTS_DIR / f"cleanup_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        data = {
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "cleanup_categories": [
                {
                    "key": cat.key,
                    "label": cat.label,
                    "size_bytes": cat.size_bytes,
                    "paths": list(cat.paths),
                }
                for cat in categories
            ],
            "downloads_old_files": {
                "days_old": days,
                "root": str(downloads),
                "count": len(old_files),
                "files": [str(path) for path in old_files[:100]],
            },
        }
        target.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception as exc:
        return ToolResult(False, title, "Could not create cleanup report.", errors=[str(exc)])
    total = sum(cat.size_bytes for cat in categories)
    return ToolResult(
        True,
        title,
        f"Cleanup report written to {target}.",
        [
            f"Scanned cleanup categories: {len(categories)} ({sysinfo.format_bytes(total)})",
            f"Downloads files older than {days} days: {len(old_files)}",
            str(target),
        ],
    )


def clean_downloads_old_files(days_old=30):
    title = "Clean Old Downloads"
    try:
        days, downloads, old_files = _downloads_files_older_than(days_old)
    except Exception as exc:
        return ToolResult(False, title, "Could not scan Downloads.", errors=[str(exc)])
    if not old_files:
        return ToolResult(True, title, f"No Downloads files older than {days} days were found.", [str(downloads)])
    bytes_freed = 0
    errors = []
    deleted = 0
    for path in old_files:
        try:
            size = path.stat().st_size
            path.unlink()
            bytes_freed += size
            deleted += 1
        except OSError as exc:
            errors.append(f"{path}: {exc}")
    return ToolResult(
        not errors,
        title,
        f"Deleted {deleted} Downloads file(s) older than {days} days; freed {sysinfo.format_bytes(bytes_freed)}.",
        [str(path) for path in old_files[:12]],
        errors[:20],
    )


def empty_temp_and_recycle_bin():
    title = "Clean Temp and Recycle Bin"
    temp_result = clean_cleanup_categories_by_keys(["user_temp", "windows_temp"])
    recycle_result = empty_recycle_bin()
    details = []
    errors = []
    for result in (temp_result, recycle_result):
        details.append(f"{result.title}: {result.summary}")
        details.extend(result.details[:6])
        errors.extend(result.errors)
    return ToolResult(
        temp_result.success and recycle_result.success,
        title,
        "Temp files and Recycle Bin cleanup finished.",
        details[:16],
        errors,
    )


def open_large_file_location(file_path):
    title = "Open Large File Location"
    if not is_windows():
        return windows_only_result(title)
    raw = str(file_path or "").strip()
    if not raw:
        return ToolResult(False, title, "No file was selected.", errors=["Missing file path"])
    try:
        path = Path(raw).expanduser().resolve()
        allowed_roots = [
            Path.home().resolve(),
            (Path.home() / "Downloads").resolve(),
            (Path.home() / "Desktop").resolve(),
            (Path.home() / "Documents").resolve(),
            (Path.home() / "Pictures").resolve(),
        ]
        if not path.is_file():
            return ToolResult(False, title, "That file does not exist.", errors=[str(path)])
        if not any(os.path.commonpath([str(path), str(root)]) == str(root) for root in allowed_roots):
            return ToolResult(False, title, "File must be under an allowlisted user folder.", errors=[str(path)])
        code, _stdout, stderr = _run_command(["explorer.exe", "/select,", str(path)], timeout=10)
    except (OSError, ValueError) as exc:
        return ToolResult(False, title, "Could not open the file location.", errors=[str(exc)])
    if code != 0 and stderr:
        return ToolResult(False, title, "Could not open the file location.", errors=[stderr])
    return ToolResult(True, title, f"Opened location for {path.name}.", [str(path)])


THEME_KEYS = frozenset({"light", "dark"})


def check_windows_version():
    title = "Windows Version"
    if not is_windows():
        return windows_only_result(title)
    details = [
        f"System: {platform.system()} {platform.release()}",
        f"Version: {platform.version()}",
        f"Architecture: {platform.machine()}",
        f"Computer: {platform.node()}",
    ]
    data, error = _run_json_powershell(
        "("
        "Get-CimInstance Win32_OperatingSystem | "
        "Select-Object Caption,Version,BuildNumber,OSArchitecture,InstallDate"
        ") | ConvertTo-Json -Compress",
        timeout=20,
    )
    if data:
        details.extend(
            [
                f"Caption: {data.get('Caption', '')}",
                f"Build: {data.get('BuildNumber', '')}",
                f"OS architecture: {data.get('OSArchitecture', '')}",
                f"Install date: {data.get('InstallDate', '')}",
            ]
        )
    elif error:
        details.append(f"Extra details unavailable: {error}")
    caption = (data or {}).get("Caption") or f"Windows {platform.release()}"
    build = (data or {}).get("BuildNumber") or platform.version()
    return ToolResult(True, title, f"{caption} (build {build}).", details)


def check_windows_activation():
    title = "Windows Activation"
    if not is_windows():
        return windows_only_result(title)
    data, error = _run_json_powershell(
        "$status = @{ "
        "0='Unlicensed'; 1='Licensed'; 2='OOBGrace'; 3='OOTGrace'; "
        "4='NonGenuineGrace'; 5='Notification'; 6='ExtendedGrace' }; "
        "Get-CimInstance SoftwareLicensingProduct -ErrorAction SilentlyContinue | "
        "Where-Object { $_.PartialProductKey -and $_.Name -match 'Windows' } | "
        "Select-Object Name,Description,PartialProductKey,"
        "@{n='LicenseStatusText';e={$status[[int]$_.LicenseStatus]}},LicenseStatus | "
        "ConvertTo-Json -Compress",
        timeout=30,
    )
    if error and not data:
        return ToolResult(False, title, "Could not read Windows activation status.", errors=[error])
    items = _as_list(data)
    if not items:
        return ToolResult(True, title, "No Windows licensing products with a product key were found.", [])
    details = []
    for item in items[:8]:
        details.append(
            f"{item.get('Name', 'Windows')} — {item.get('LicenseStatusText', 'unknown')} "
            f"(key …{item.get('PartialProductKey', '')})"
        )
    licensed = any(str(item.get("LicenseStatus")) == "1" for item in items)
    summary = "Windows appears licensed." if licensed else "Windows may not be fully licensed."
    return ToolResult(True, title, summary, details)


def check_bitlocker_status():
    title = "BitLocker Status"
    if not is_windows():
        return windows_only_result(title)
    data, error = _run_json_powershell(
        "Get-BitLockerVolume -ErrorAction SilentlyContinue | "
        "Select-Object MountPoint,VolumeStatus,ProtectionStatus,EncryptionPercentage,VolumeType | "
        "ConvertTo-Json -Compress",
        timeout=30,
    )
    if error and not data:
        return ToolResult(
            False,
            title,
            "Could not read BitLocker status (may need elevation).",
            errors=[error],
        )
    volumes = _as_list(data)
    if not volumes:
        return ToolResult(True, title, "No BitLocker volumes were reported.", [])
    details = []
    for volume in volumes:
        details.append(
            f"{volume.get('MountPoint', '?')} — {volume.get('VolumeStatus', '')} / "
            f"protection {volume.get('ProtectionStatus', '')} "
            f"({volume.get('EncryptionPercentage', '')}% encrypted)"
        )
    protected = sum(1 for volume in volumes if str(volume.get("ProtectionStatus")) in {"1", "On", "on"})
    return ToolResult(
        True,
        title,
        f"{protected} of {len(volumes)} volume(s) report BitLocker protection on.",
        details,
    )


def check_tpm_secure_boot():
    title = "TPM & Secure Boot"
    if not is_windows():
        return windows_only_result(title)
    data, error = _run_json_powershell(
        "$secure = $null; "
        "try { $secure = Confirm-SecureBootUEFI -ErrorAction Stop } catch { $secure = $null }; "
        "$tpm = Get-Tpm -ErrorAction SilentlyContinue | "
        "Select-Object TpmPresent,TpmReady,TpmEnabled,TpmActivated; "
        "[pscustomobject]@{ "
        "SecureBoot=$secure; "
        "TpmPresent=$tpm.TpmPresent; TpmReady=$tpm.TpmReady; "
        "TpmEnabled=$tpm.TpmEnabled; TpmActivated=$tpm.TpmActivated "
        "} | ConvertTo-Json -Compress",
        timeout=25,
    )
    if error and not data:
        return ToolResult(False, title, "Could not read TPM/Secure Boot status.", errors=[error])
    details = [
        f"Secure Boot: {data.get('SecureBoot')}",
        f"TPM present: {data.get('TpmPresent')}",
        f"TPM ready: {data.get('TpmReady')}",
        f"TPM enabled: {data.get('TpmEnabled')}",
        f"TPM activated: {data.get('TpmActivated')}",
    ]
    secure = data.get("SecureBoot")
    tpm_ok = bool(data.get("TpmPresent")) and bool(data.get("TpmReady"))
    summary = (
        f"Secure Boot={'on' if secure else 'off/unavailable'}; "
        f"TPM={'ready' if tpm_ok else 'not ready/absent'}."
    )
    return ToolResult(True, title, summary, details)


def check_system_volume():
    title = "System Volume"
    if not is_windows():
        return windows_only_result(title)
    try:
        from app import audio_control

        info = audio_control.get_system_volume()
    except Exception as exc:
        return ToolResult(False, title, "Could not read system volume.", errors=[str(exc)])
    muted = "muted" if info.get("muted") else "unmuted"
    return ToolResult(
        True,
        title,
        f"System volume is {info.get('percent', 0)}% ({muted}).",
        [f"Level: {info.get('level', 0):.2f}", f"Muted: {info.get('muted')}"],
    )


def set_system_volume(level):
    title = "Set System Volume"
    if not is_windows():
        return windows_only_result(title)
    try:
        clamped = max(0.0, min(1.0, float(level)))
    except (TypeError, ValueError):
        return ToolResult(False, title, "Volume level must be a number between 0 and 1.")
    try:
        from app import audio_control

        ok = audio_control.set_system_volume(clamped)
    except Exception as exc:
        return ToolResult(False, title, "Could not set system volume.", errors=[str(exc)])
    if not ok:
        return ToolResult(False, title, "Could not set system volume.")
    return ToolResult(True, title, f"System volume set to {int(round(clamped * 100))}%.")


def mute_system_audio(muted=True):
    title = "Mute System Audio"
    if not is_windows():
        return windows_only_result(title)
    try:
        from app import audio_control

        ok = audio_control.set_system_mute(bool(muted))
    except Exception as exc:
        return ToolResult(False, title, "Could not update system mute.", errors=[str(exc)])
    if not ok:
        return ToolResult(False, title, "Could not update system mute.")
    return ToolResult(
        True,
        title,
        "System audio muted." if muted else "System audio unmuted.",
    )


def lock_workstation():
    title = "Lock Workstation"
    if not is_windows():
        return windows_only_result(title)
    code, _stdout, stderr = _run_command(
        ["rundll32.exe", "user32.dll,LockWorkStation"],
        timeout=10,
    )
    # LockWorkStation often returns immediately; treat launch success as ok.
    if code not in (0, None) and stderr:
        return ToolResult(False, title, "Could not lock the workstation.", errors=[stderr])
    return ToolResult(True, title, "Lock workstation requested.")


def sleep_pc():
    title = "Sleep PC"
    if not is_windows():
        return windows_only_result(title)
    # First arg 0 = sleep (not hibernate), force=1, disable wake events=0.
    code, _stdout, stderr = _run_command(
        ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
        timeout=15,
    )
    if code != 0 and stderr:
        return ToolResult(False, title, "Could not put the PC to sleep.", errors=[stderr])
    return ToolResult(True, title, "Sleep requested.")


def list_scheduled_tasks(limit=40):
    title = "Scheduled Tasks"
    if not is_windows():
        return windows_only_result(title)
    capped = max(1, min(int(limit or 40), 80))
    data, error = _run_json_powershell(
        f"Get-ScheduledTask -ErrorAction SilentlyContinue | "
        f"Where-Object {{ $_.State -ne 'Disabled' }} | "
        f"Select-Object -First {capped} TaskName,TaskPath,State | "
        f"ConvertTo-Json -Compress",
        timeout=45,
    )
    if error and not data:
        return ToolResult(False, title, "Could not list scheduled tasks.", errors=[error])
    tasks = _as_list(data)
    details = [
        f"{item.get('TaskPath', '')}{item.get('TaskName', '')} — {item.get('State', '')}"
        for item in tasks
    ]
    return ToolResult(True, title, f"{len(tasks)} non-disabled scheduled task(s) listed.", details)


def check_proxy_settings():
    title = "Proxy Settings"
    if not is_windows():
        return windows_only_result(title)
    details = []
    code, stdout, stderr = _run_command(["netsh", "winhttp", "show", "proxy"], timeout=15)
    if stdout:
        details.extend(line.strip() for line in stdout.splitlines() if line.strip())
    data, error = _run_json_powershell(
        "$p = Get-ItemProperty -Path 'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Internet Settings' "
        "-ErrorAction SilentlyContinue; "
        "[pscustomobject]@{ ProxyEnable=$p.ProxyEnable; ProxyServer=$p.ProxyServer; "
        "AutoConfigURL=$p.AutoConfigURL } | ConvertTo-Json -Compress",
        timeout=15,
    )
    if data:
        details.append(f"User ProxyEnable: {data.get('ProxyEnable')}")
        if data.get("ProxyServer"):
            details.append(f"User ProxyServer: {data.get('ProxyServer')}")
        if data.get("AutoConfigURL"):
            details.append(f"AutoConfigURL: {data.get('AutoConfigURL')}")
    elif error:
        details.append(f"User proxy read note: {error}")
    if code != 0 and not details:
        return ToolResult(False, title, "Could not read proxy settings.", errors=[stderr] if stderr else [])
    enabled = bool((data or {}).get("ProxyEnable"))
    summary = "A user proxy appears enabled." if enabled else "No user proxy enable flag is set."
    return ToolResult(True, title, summary, details)


def list_wifi_profiles():
    title = "Wi-Fi Profiles"
    if not is_windows():
        return windows_only_result(title)
    code, stdout, stderr = _run_command(["netsh", "wlan", "show", "profiles"], timeout=20)
    if code != 0:
        return ToolResult(False, title, "Could not list Wi-Fi profiles.", errors=[stderr or stdout])
    profiles = []
    for line in (stdout or "").splitlines():
        lowered = line.lower()
        if "all user profile" in lowered or "user profile" in lowered:
            if ":" in line:
                name = line.split(":", 1)[1].strip()
                if name:
                    profiles.append(name)
    # Never request or include keys/passwords.
    details = profiles[:60]
    return ToolResult(
        True,
        title,
        f"{len(details)} Wi-Fi profile name(s) found (passwords not read).",
        details,
    )


def start_defender_quick_scan():
    title = "Defender Quick Scan"
    if not is_windows():
        return windows_only_result(title)
    code, stdout, stderr = _run_powershell(
        "Start-MpScan -ScanType QuickScan -ErrorAction Stop",
        timeout=600,
    )
    if code != 0:
        # Fallback to MpCmdRun when PowerShell cmdlet is unavailable.
        mp = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Windows Defender" / "MpCmdRun.exe"
        if mp.exists():
            code, stdout, stderr = _run_command([str(mp), "-Scan", "-ScanType", "1"], timeout=600)
    details = [line.strip() for line in (stdout or "").splitlines() if line.strip()][-20:]
    success = code == 0
    return ToolResult(
        success,
        title,
        "Defender quick scan finished." if success else "Defender quick scan failed or needs elevation.",
        details,
        [stderr] if stderr else [],
    )


def repair_windows_update_basic():
    title = "Repair Windows Update Services"
    if not is_windows():
        return windows_only_result(title)
    services = ("wuauserv", "BITS", "cryptsvc")
    details = []
    errors = []
    for service in services:
        code, stdout, stderr = _run_powershell(
            f"Restart-Service -Name {_ps_quote(service)} -Force -ErrorAction Stop",
            timeout=45,
        )
        ok = code == 0
        details.append(f"{service}: {'restarted' if ok else 'failed'}")
        if stdout:
            details.append(stdout)
        if stderr and not ok:
            errors.append(f"{service}: {stderr}")
    return ToolResult(
        not errors,
        title,
        "Windows Update-related services restarted." if not errors else "Some Windows Update services could not be restarted.",
        details,
        errors,
    )


def flush_arp_cache():
    title = "Flush ARP Cache"
    if not is_windows():
        return windows_only_result(title)
    code, stdout, stderr = _run_command(
        ["netsh", "interface", "ip", "delete", "arpcache"],
        timeout=20,
    )
    success = code == 0
    return ToolResult(
        success,
        title,
        "ARP cache flushed." if success else "Could not flush the ARP cache.",
        [stdout] if stdout else [],
        [stderr] if stderr else [],
    )


def generate_battery_health_report():
    title = "Battery Health Report"
    if not is_windows():
        return windows_only_result(title)
    try:
        REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        target = REPORTS_DIR / f"battery_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.html"
        code, stdout, stderr = _run_command(
            ["powercfg", "/batteryreport", "/output", str(target)],
            timeout=60,
        )
    except Exception as exc:
        return ToolResult(False, title, "Could not generate a battery report.", errors=[str(exc)])
    if code != 0:
        return ToolResult(
            False,
            title,
            "Battery report failed (desktop PCs without a battery may not support this).",
            errors=[stderr or stdout],
        )
    return ToolResult(True, title, f"Battery report written to {target}.", [str(target)])


def check_time_sync():
    title = "Time Sync"
    if not is_windows():
        return windows_only_result(title)
    code, stdout, stderr = _run_command(["w32tm", "/query", "/status"], timeout=20)
    details = [line.strip() for line in (stdout or "").splitlines() if line.strip()][:20]
    if code != 0 and not details:
        return ToolResult(False, title, "Could not query Windows time sync status.", errors=[stderr])
    source = next((line for line in details if line.lower().startswith("source:")), "Source unknown")
    return ToolResult(True, title, source, details)


def list_local_users():
    title = "Local Users"
    if not is_windows():
        return windows_only_result(title)
    data, error = _run_json_powershell(
        "Get-LocalUser -ErrorAction SilentlyContinue | "
        "Select-Object Name,Enabled,LastLogon,Description | ConvertTo-Json -Compress",
        timeout=25,
    )
    if error and not data:
        return ToolResult(False, title, "Could not list local users.", errors=[error])
    users = _as_list(data)
    details = []
    for user in users[:40]:
        enabled = "enabled" if user.get("Enabled") else "disabled"
        details.append(
            f"{user.get('Name', '')} — {enabled}; last logon {user.get('LastLogon') or 'n/a'}"
        )
    enabled_count = sum(1 for user in users if user.get("Enabled"))
    return ToolResult(
        True,
        title,
        f"{enabled_count} enabled local user(s) of {len(users)} listed.",
        details,
    )


def check_default_browser():
    title = "Default Browser"
    if not is_windows():
        return windows_only_result(title)
    data, error = _run_json_powershell(
        "$https = Get-ItemProperty -Path "
        "'HKCU:\\Software\\Microsoft\\Windows\\Shell\\Associations\\UrlAssociations\\https\\UserChoice' "
        "-ErrorAction SilentlyContinue; "
        "$http = Get-ItemProperty -Path "
        "'HKCU:\\Software\\Microsoft\\Windows\\Shell\\Associations\\UrlAssociations\\http\\UserChoice' "
        "-ErrorAction SilentlyContinue; "
        "[pscustomobject]@{ HttpsProgId=$https.ProgId; HttpProgId=$http.ProgId } | "
        "ConvertTo-Json -Compress",
        timeout=15,
    )
    if error and not data:
        return ToolResult(False, title, "Could not read the default browser association.", errors=[error])
    prog = (data or {}).get("HttpsProgId") or (data or {}).get("HttpProgId") or "unknown"
    return ToolResult(
        True,
        title,
        f"Default HTTPS handler ProgId: {prog}.",
        [
            f"HTTPS: {(data or {}).get('HttpsProgId', '')}",
            f"HTTP: {(data or {}).get('HttpProgId', '')}",
        ],
    )


def check_windows_theme():
    title = "Windows Theme"
    if not is_windows():
        return windows_only_result(title)
    data, error = _run_json_powershell(
        "$p = Get-ItemProperty -Path "
        "'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize' "
        "-ErrorAction SilentlyContinue; "
        "[pscustomobject]@{ AppsUseLightTheme=$p.AppsUseLightTheme; "
        "SystemUsesLightTheme=$p.SystemUsesLightTheme } | ConvertTo-Json -Compress",
        timeout=15,
    )
    if error and not data:
        return ToolResult(False, title, "Could not read Windows theme settings.", errors=[error])
    apps_light = bool((data or {}).get("AppsUseLightTheme", 1))
    system_light = bool((data or {}).get("SystemUsesLightTheme", 1))
    return ToolResult(
        True,
        title,
        f"Apps theme: {'light' if apps_light else 'dark'}; system theme: "
        f"{'light' if system_light else 'dark'}.",
        [
            f"AppsUseLightTheme: {(data or {}).get('AppsUseLightTheme')}",
            f"SystemUsesLightTheme: {(data or {}).get('SystemUsesLightTheme')}",
        ],
    )


def set_windows_theme(theme_name):
    title = "Set Windows Theme"
    if not is_windows():
        return windows_only_result(title)
    key = str(theme_name or "").strip().lower()
    if key not in THEME_KEYS:
        return ToolResult(
            False,
            title,
            "Theme must be light or dark.",
            errors=[f"Allowed themes: {', '.join(sorted(THEME_KEYS))}"],
        )
    value = 1 if key == "light" else 0
    code, stdout, stderr = _run_powershell(
        "$path = 'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize'; "
        f"Set-ItemProperty -Path $path -Name AppsUseLightTheme -Value {value} -Type DWord; "
        f"Set-ItemProperty -Path $path -Name SystemUsesLightTheme -Value {value} -Type DWord",
        timeout=15,
    )
    success = code == 0
    return ToolResult(
        success,
        title,
        f"Windows theme set to {key}." if success else "Could not set Windows theme.",
        [stdout] if stdout else [],
        [stderr] if stderr else [],
    )


def restart_audio_service():
    title = "Restart Audio Service"
    if not is_windows():
        return windows_only_result(title)
    code, stdout, stderr = _run_powershell(
        "Restart-Service -Name Audiosrv -Force -ErrorAction Stop",
        timeout=45,
    )
    success = code == 0
    return ToolResult(
        success,
        title,
        "Windows Audio service restarted." if success else "Could not restart the Windows Audio service.",
        [stdout] if stdout else [],
        [stderr] if stderr else [],
    )


def restart_audio_stack():
    result = restart_audio_service()
    return ToolResult(result.success, "Restart Audio Stack", result.summary, result.details, result.errors)


def restart_bluetooth_stack():
    title = "Restart Bluetooth Stack"
    if not is_windows():
        return windows_only_result(title)
    code, stdout, stderr = _run_powershell(
        "Restart-Service -Name bthserv -Force -ErrorAction Stop",
        timeout=45,
    )
    success = code == 0
    return ToolResult(
        success,
        title,
        "Bluetooth service restarted." if success else "Could not restart the Bluetooth service.",
        [stdout] if stdout else [],
        [stderr] if stderr else [],
    )


def clear_print_queue():
    title = "Clear Print Queue"
    if not is_windows():
        return windows_only_result(title)
    command = (
        "Stop-Service -Name Spooler -Force -ErrorAction Stop; "
        "$path = Join-Path $env:WINDIR 'System32\\spool\\PRINTERS'; "
        "$items = Get-ChildItem -LiteralPath $path -File -ErrorAction SilentlyContinue; "
        "$count = @($items).Count; "
        "$items | Remove-Item -Force -ErrorAction SilentlyContinue; "
        "Start-Service -Name Spooler -ErrorAction Stop; "
        "[pscustomobject]@{Deleted=$count} | ConvertTo-Json -Compress"
    )
    data, error = _run_json_powershell(command, timeout=60)
    if error and not data:
        return ToolResult(False, title, "Could not clear the print queue.", errors=[error])
    deleted = int((data or {}).get("Deleted") or 0)
    return ToolResult(True, title, f"Cleared {deleted} queued print file(s).", [f"Deleted: {deleted}"])


def set_sleep_timeout(ac_minutes=None, dc_minutes=None):
    return _set_power_timeout("Set Sleep Timeout", "standby-timeout", ac_minutes, dc_minutes)


def set_display_sleep_timeout(ac_minutes=None, dc_minutes=None):
    return _set_power_timeout("Set Display Sleep Timeout", "monitor-timeout", ac_minutes, dc_minutes)


def _set_power_timeout(title, setting_prefix, ac_minutes=None, dc_minutes=None):
    if not is_windows():
        return windows_only_result(title)
    details = []
    errors = []
    values = (("ac", ac_minutes), ("dc", dc_minutes))
    for mode, value in values:
        if value is None:
            continue
        try:
            minutes = max(0, min(int(value), 240))
        except (TypeError, ValueError):
            errors.append(f"{mode.upper()} timeout must be a number of minutes.")
            continue
        code, stdout, stderr = _run_command(
            ["powercfg", f"/change", f"{setting_prefix}-{mode}", str(minutes)],
            timeout=20,
        )
        ok = code == 0
        details.append(f"{mode.upper()}: {minutes} minute(s) ({'ok' if ok else 'failed'})")
        if stdout:
            details.append(stdout)
        if stderr and not ok:
            errors.append(f"{mode.upper()}: {stderr}")
    if not details:
        return ToolResult(False, title, "No timeout value was provided.", errors=errors or ["Missing timeout"])
    return ToolResult(
        not errors,
        title,
        "Power timeout updated." if not errors else "Some power timeout changes failed.",
        details,
        errors,
    )


def list_installed_programs_summary(limit=40):
    title = "Installed Programs"
    if not is_windows():
        return windows_only_result(title)
    capped = max(1, min(int(limit or 40), 80))
    try:
        programs = sysinfo.get_installed_programs()
    except Exception as exc:
        return ToolResult(False, title, "Could not list installed programs.", errors=[str(exc)])
    # Prefer recently installed / named entries; keep payload small.
    sorted_programs = sorted(
        programs or [],
        key=lambda item: str(item.get("name", "")).lower(),
    )
    details = []
    for item in sorted_programs[:capped]:
        name = item.get("name") or ""
        version = item.get("version") or ""
        publisher = item.get("publisher") or ""
        if not name:
            continue
        suffix = f" {version}" if version else ""
        pub = f" ({publisher})" if publisher else ""
        details.append(f"{name}{suffix}{pub}")
    return ToolResult(
        True,
        title,
        f"{len(details)} installed program(s) listed (capped).",
        details,
    )


def check_reliability_history(days=14):
    title = "Reliability History"
    if not is_windows():
        return windows_only_result(title)
    capped_days = max(1, min(int(days or 14), 30))
    data, error = _run_json_powershell(
        f"$since = (Get-Date).AddDays(-{capped_days}); "
        "Get-WinEvent -FilterHashtable @{LogName='Application'; Level=2,3; StartTime=$since} "
        "-MaxEvents 25 -ErrorAction SilentlyContinue | "
        "ForEach-Object { "
        "$msg = if ($_.Message) { ($_.Message -split [Environment]::NewLine)[0] } else { '' }; "
        "[pscustomobject]@{ Time=$_.TimeCreated; Id=$_.Id; Provider=$_.ProviderName; "
        "Level=$_.LevelDisplayName; Message=$msg } "
        "} | ConvertTo-Json -Compress",
        timeout=45,
    )
    if error and not data:
        return ToolResult(False, title, "Could not read recent application errors.", errors=[error])
    events = _as_list(data)
    details = []
    for event in events:
        message = str(event.get("Message") or "").strip()
        if len(message) > 120:
            message = message[:117] + "..."
        details.append(
            f"{event.get('Time', '')} [{event.get('Level', '')}] "
            f"{event.get('Provider', '')} ({event.get('Id', '')}): {message}"
        )
    return ToolResult(
        True,
        title,
        f"{len(events)} recent application warning/error event(s) in the last {capped_days} day(s).",
        details,
    )
