from datetime import datetime
from unittest.mock import patch

from app.assistant_core import (
    ASSISTANT_SKILLS,
    ASSISTANT_TOOLS,
    SKILL_DOMAINS,
    AssistantSnapshot,
    LOW_RISK,
    MEDIUM_RISK,
    READ_ONLY,
    skill_request_to_action,
    validate_skill_request,
    execute_assistant_action,
    AssistantAction,
)
from app import toolbox
from app.toolbox import ToolResult


NEW_WAVE_SKILLS = (
    "clear_app_audio_route",
    "delete_saved_layout",
    "list_saved_layouts",
    "check_disk_free_space",
    "list_printers",
    "list_usb_devices",
    "list_running_services",
    "list_third_party_services",
    "check_service_status",
    "list_problem_devices",
    "check_listening_ports",
    "check_bluetooth_status",
    "check_unexpected_shutdowns",
    "check_component_store_health",
    "scan_volume_errors",
    "restart_print_spooler",
    "start_sfc_scan",
    "open_services_manager",
    "open_disk_cleanup",
    "open_windows_troubleshooter",
)

WINDOWS_OS_WAVE_SKILLS = (
    "check_windows_version",
    "check_windows_activation",
    "check_bitlocker_status",
    "check_tpm_secure_boot",
    "check_system_volume",
    "set_system_volume",
    "mute_system_audio",
    "lock_workstation",
    "sleep_pc",
    "list_scheduled_tasks",
    "check_proxy_settings",
    "list_wifi_profiles",
    "start_defender_quick_scan",
    "flush_arp_cache",
    "generate_battery_health_report",
    "check_time_sync",
    "list_local_users",
    "check_default_browser",
    "check_windows_theme",
    "set_windows_theme",
    "restart_audio_service",
    "list_installed_programs",
    "check_reliability_history",
    "open_event_viewer",
    "open_system_information",
    "open_performance_monitor",
    "open_disk_management",
)

USEFUL_ACTION_SKILLS = (
    "close_app",
    "restart_app",
    "open_app_settings",
    "disable_startup_app",
    "fix_internet_basic",
    "set_dns_provider",
    "reset_dns_to_automatic",
    "open_wifi_settings",
    "open_proxy_settings",
    "open_network_reset_settings",
    "clean_downloads_old_files",
    "empty_temp_and_recycle_bin",
    "open_large_file_location",
    "create_cleanup_report",
    "repair_windows_update_basic",
    "run_defender_quick_scan",
    "restart_audio_stack",
    "restart_bluetooth_stack",
    "clear_print_queue",
    "set_sleep_timeout",
    "set_display_sleep_timeout",
    "set_default_printer",
    "open_printer_queue",
    "toggle_night_light_settings",
)


def test_new_wave_skills_are_registered():
    for name in (
        "empty_recycle_bin",
        "clean_temp_files",
        "list_network_adapters",
        "check_dns_resolve",
        "open_task_manager",
        "capture_layout_snapshot",
        "set_default_audio_device",
        *NEW_WAVE_SKILLS,
        *WINDOWS_OS_WAVE_SKILLS,
        *USEFUL_ACTION_SKILLS,
    ):
        assert name in ASSISTANT_SKILLS
        assert name in SKILL_DOMAINS


def test_skill_domains_cover_all_skills():
    assert set(SKILL_DOMAINS) == set(ASSISTANT_SKILLS)


def test_empty_recycle_bin_requires_confirmation():
    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "empty_recycle_bin",
        "arguments": {},
    }, AssistantSnapshot(datetime.now()))

    assert message == ""
    assert action.kind == "empty_recycle_bin"
    assert action.risk == MEDIUM_RISK
    assert action.requires_confirmation is True


def test_check_dns_resolve_defaults_host():
    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "check_dns_resolve",
        "arguments": {},
    }, AssistantSnapshot(datetime.now()))

    assert message == ""
    assert action.kind == "check_dns_resolve"
    assert action.risk == READ_ONLY
    assert action.payload == {"host": "one.one.one.one"}


def test_set_default_audio_device_resolves_from_snapshot():
    snapshot = AssistantSnapshot(
        datetime.now(),
        audio_devices=[{"id": "dev-1", "name": "Speakers", "is_default": True}],
    )
    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "set_default_audio_device",
        "arguments": {"device_name": "Speakers"},
    }, snapshot)

    assert message == ""
    assert action.payload == {"device_id": "dev-1"}
    assert action.requires_confirmation is True


def test_clear_app_audio_route_resolves_from_snapshot():
    snapshot = AssistantSnapshot(
        datetime.now(),
        audio_sessions=[{
            "pid": 42,
            "display_name": "Chrome",
            "process_name": "chrome.exe",
        }],
    )
    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "clear_app_audio_route",
        "arguments": {"app": "chrome"},
    }, snapshot)

    assert message == ""
    assert action.kind == "clear_app_audio_route"
    assert action.requires_confirmation is True
    assert action.risk == LOW_RISK
    assert action.payload["pid"] == 42


def test_delete_saved_layout_resolves_from_snapshot():
    snapshot = AssistantSnapshot(
        datetime.now(),
        saved_layouts=[{"id": "lay-1", "name": "Work"}],
    )
    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "delete_saved_layout",
        "arguments": {"layout_name": "Work"},
    }, snapshot)

    assert message == ""
    assert action.kind == "delete_saved_layout"
    assert action.requires_confirmation is True
    assert action.risk == MEDIUM_RISK
    assert action.payload == {"layout_id": "lay-1"}


def test_check_service_status_rejects_unknown_key():
    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "check_service_status",
        "arguments": {"service": "malware_service"},
    }, AssistantSnapshot(datetime.now()))

    assert action is None
    assert "allowlist" in message.lower()


def test_check_service_status_accepts_allowlisted_key():
    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "check_service_status",
        "arguments": {"service": "spooler"},
    }, AssistantSnapshot(datetime.now()))

    assert message == ""
    assert action.kind == "check_service_status"
    assert action.payload == {"service": "spooler"}
    assert action.risk == READ_ONLY


def test_open_windows_troubleshooter_rejects_unknown_key():
    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "open_windows_troubleshooter",
        "arguments": {"troubleshooter": "registry"},
    }, AssistantSnapshot(datetime.now()))

    assert action is None
    assert "troubleshooter" in message.lower()


def test_open_windows_troubleshooter_accepts_allowlisted_key():
    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "open_windows_troubleshooter",
        "arguments": {"troubleshooter": "printer"},
    }, AssistantSnapshot(datetime.now()))

    assert message == ""
    assert action.payload == {"troubleshooter": "printer"}
    assert action.requires_confirmation is False


def test_restart_print_spooler_and_sfc_require_confirmation():
    for skill_name in ("restart_print_spooler", "start_sfc_scan"):
        action, message = skill_request_to_action({
            "type": "skill_request",
            "skill": skill_name,
            "arguments": {},
        }, AssistantSnapshot(datetime.now()))
        assert message == ""
        assert action.requires_confirmation is True
        assert action.risk == MEDIUM_RISK


def test_scan_downloads_large_files_maps_to_scan_large_files():
    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "scan_downloads_large_files",
        "arguments": {"min_size_mb": 200},
    }, AssistantSnapshot(datetime.now()))

    assert message == ""
    assert action.kind == "scan_large_files"
    assert action.payload["min_size_mb"] == 200
    assert "Downloads" in action.payload["root"]


def test_open_storage_settings_page_allowed():
    result = validate_skill_request({
        "type": "skill_request",
        "skill": "open_windows_settings",
        "arguments": {"page": "storage"},
    })
    assert result.success
    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "open_windows_settings",
        "arguments": {"page": "storage"},
    }, AssistantSnapshot(datetime.now()))
    assert message == ""
    assert action.payload == {"page": "storage"}


def test_new_tools_exist_for_new_skills():
    for name in (*NEW_WAVE_SKILLS, *WINDOWS_OS_WAVE_SKILLS, *USEFUL_ACTION_SKILLS):
        skill = ASSISTANT_SKILLS[name]
        assert skill.action_kind in ASSISTANT_TOOLS


def test_toolbox_service_and_troubleshooter_allowlists():
    assert "spooler" in toolbox.SERVICE_STATUS_KEYS
    assert "printer" in toolbox.TROUBLESHOOTER_KEYS


def test_set_system_volume_clamps_and_confirms():
    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "set_system_volume",
        "arguments": {"level": 1.5},
    }, AssistantSnapshot(datetime.now()))

    assert message == ""
    assert action.kind == "set_system_volume"
    assert action.payload == {"level": 1.0}
    assert action.requires_confirmation is True
    assert action.risk == LOW_RISK


def test_set_windows_theme_rejects_unknown():
    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "set_windows_theme",
        "arguments": {"theme": "neon"},
    }, AssistantSnapshot(datetime.now()))

    assert action is None
    assert "light or dark" in message.lower()


def test_set_windows_theme_accepts_dark():
    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "set_windows_theme",
        "arguments": {"theme": "dark"},
    }, AssistantSnapshot(datetime.now()))

    assert message == ""
    assert action.payload == {"theme": "dark"}
    assert action.requires_confirmation is True


def test_lock_and_sleep_require_confirmation():
    for skill_name, risk in (("lock_workstation", LOW_RISK), ("sleep_pc", MEDIUM_RISK)):
        action, message = skill_request_to_action({
            "type": "skill_request",
            "skill": skill_name,
            "arguments": {},
        }, AssistantSnapshot(datetime.now()))
        assert message == ""
        assert action.requires_confirmation is True
        assert action.risk == risk


def test_start_defender_quick_scan_requires_confirmation():
    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "start_defender_quick_scan",
        "arguments": {},
    }, AssistantSnapshot(datetime.now()))
    assert message == ""
    assert action.requires_confirmation is True
    assert action.risk == MEDIUM_RISK


def test_open_event_viewer_no_confirmation():
    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "open_event_viewer",
        "arguments": {},
    }, AssistantSnapshot(datetime.now()))
    assert message == ""
    assert action.requires_confirmation is False
    assert action.risk == LOW_RISK


def test_open_windows_security_settings_page_allowed():
    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "open_windows_settings",
        "arguments": {"page": "windows_security"},
    }, AssistantSnapshot(datetime.now()))
    assert message == ""
    assert action.payload == {"page": "windows_security"}


def test_check_reliability_history_clamps_days():
    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "check_reliability_history",
        "arguments": {"days": 99},
    }, AssistantSnapshot(datetime.now()))
    assert message == ""
    assert action.payload == {"days": 30}


def test_theme_keys_allowlist():
    assert "light" in toolbox.THEME_KEYS
    assert "dark" in toolbox.THEME_KEYS


def test_set_dns_provider_resolves_adapter_and_rejects_unknown_provider():
    snapshot = AssistantSnapshot(
        datetime.now(),
        network_adapters=[{"name": "Wi-Fi", "is_up": True}],
    )
    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "set_dns_provider",
        "arguments": {"provider": "cloudflare"},
    }, snapshot)

    assert message == ""
    assert action.kind == "set_dns_provider"
    assert action.payload == {"adapter_name": "Wi-Fi", "provider": "cloudflare"}
    assert action.requires_confirmation is True
    assert action.risk == MEDIUM_RISK

    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "set_dns_provider",
        "arguments": {"provider": "custom"},
    }, snapshot)
    assert action is None
    assert "cloudflare" in message.lower()


def test_reset_dns_to_automatic_resolves_adapter():
    snapshot = AssistantSnapshot(
        datetime.now(),
        network_adapters=[{"name": "Ethernet", "is_up": True}],
    )
    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "reset_dns_to_automatic",
        "arguments": {},
    }, snapshot)

    assert message == ""
    assert action.kind == "reset_dns_to_automatic"
    assert action.payload == {"adapter_name": "Ethernet"}
    assert action.requires_confirmation is True


def test_close_and_restart_app_require_snapshot_and_confirmation(monkeypatch):
    monkeypatch.setattr(
        "app.assistant_core.sysinfo.is_process_termination_allowed",
        lambda pid, name="": (True, name or "ok"),
    )
    snapshot = AssistantSnapshot(
        datetime.now(),
        top_cpu_processes=[{"pid": 77, "name": "demo.exe", "exe": r"C:\Apps\demo.exe"}],
    )

    close_action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "close_app",
        "arguments": {"app": "demo"},
    }, snapshot)
    assert message == ""
    assert close_action.payload == {"pid": 77}
    assert close_action.requires_confirmation is True

    restart_action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "restart_app",
        "arguments": {"process_name": "demo"},
    }, snapshot)
    assert message == ""
    assert restart_action.payload == {"pid": 77, "executable_path": r"C:\Apps\demo.exe"}
    assert restart_action.requires_confirmation is True


def test_restart_app_rejects_when_executable_path_missing(monkeypatch):
    monkeypatch.setattr(
        "app.assistant_core.sysinfo.is_process_termination_allowed",
        lambda pid, name="": (True, name or "ok"),
    )
    snapshot = AssistantSnapshot(
        datetime.now(),
        top_cpu_processes=[{"pid": 77, "name": "demo.exe"}],
    )
    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "restart_app",
        "arguments": {"app": "demo"},
    }, snapshot)
    assert action is None
    assert "executable path" in message.lower()


def test_disable_startup_app_wraps_existing_startup_toggle():
    snapshot = AssistantSnapshot(
        datetime.now(),
        startup_items=[{"name": "Teams", "source": "HKCU\\Run", "command": "teams.exe"}],
    )
    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "disable_startup_app",
        "arguments": {"name": "teams"},
    }, snapshot)

    assert message == ""
    assert action.kind == "disable_startup_app"
    assert action.payload == {"name": "Teams", "source": "HKCU\\Run", "command": "teams.exe"}
    assert action.requires_confirmation is True


def test_timeout_and_download_age_clamps():
    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "set_sleep_timeout",
        "arguments": {"ac_minutes": 999, "dc_minutes": -5},
    }, AssistantSnapshot(datetime.now()))
    assert message == ""
    assert action.payload == {"ac_minutes": 240, "dc_minutes": 0}
    assert action.requires_confirmation is True
    assert action.risk == LOW_RISK

    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "clean_downloads_old_files",
        "arguments": {"days_old": 1},
    }, AssistantSnapshot(datetime.now()))
    assert message == ""
    assert action.payload == {"days_old": 7}
    assert action.requires_confirmation is True


def test_printer_actions_resolve_from_installed_printers(monkeypatch):
    monkeypatch.setattr(
        "app.assistant_core.sysinfo.list_printers",
        lambda: [{"name": "Office Printer", "is_default": False}],
    )
    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "set_default_printer",
        "arguments": {"printer": "office"},
    }, AssistantSnapshot(datetime.now()))
    assert message == ""
    assert action.payload == {"printer_name": "Office Printer"}
    assert action.requires_confirmation is True

    action, message = skill_request_to_action({
        "type": "skill_request",
        "skill": "open_printer_queue",
        "arguments": {"printer_name": "office"},
    }, AssistantSnapshot(datetime.now()))
    assert message == ""
    assert action.payload == {"printer_name": "Office Printer"}
    assert action.requires_confirmation is False


def test_settings_alias_skills_map_to_allowed_pages():
    cases = {
        "open_app_settings": "app_settings",
        "open_wifi_settings": "wifi",
        "open_proxy_settings": "proxy",
        "open_network_reset_settings": "network_reset",
        "toggle_night_light_settings": "night_light",
    }
    for skill, page in cases.items():
        action, message = skill_request_to_action({
            "type": "skill_request",
            "skill": skill,
            "arguments": {},
        }, AssistantSnapshot(datetime.now()))
        assert message == ""
        assert action.kind == "open_windows_settings"
        assert action.payload == {"page": page}


def test_useful_action_dispatch_calls_toolbox_helper():
    with patch("app.assistant_core.toolbox.fix_internet_basic") as fix, \
         patch("app.assistant_core.tool_history.add_result"), \
         patch("app.assistant_core.collect_assistant_snapshot", return_value=AssistantSnapshot(datetime.now())):
        fix.return_value = ToolResult(True, "Basic Internet Repair", "Fixed.")
        result, _snapshot = execute_assistant_action(
            AssistantAction("1", "fix_internet_basic", "Fix", "Fix", MEDIUM_RISK),
            AssistantSnapshot(datetime.now()),
        )
    assert result.success is True
    fix.assert_called_once()
