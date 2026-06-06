#!/usr/bin/env python3
"""Tests for the pure setup/onboarding helpers (no PIL/qrcode/nmcli needed)."""
import np_setup as s


def test_wifi_join_payload_basic():
    assert s.wifi_join_payload("Now Playing 042") == "WIFI:S:Now Playing 042;T:nopass;;"


def test_wifi_join_payload_escapes_metacharacters():
    # ; , : " and \ are field separators in the WiFi-QR format and must escape.
    assert s.wifi_join_payload("a;b") == "WIFI:S:a\\;b;T:nopass;;"
    assert s.wifi_join_payload('x"y:z,w') == 'WIFI:S:x\\"y\\:z\\,w;T:nopass;;'
    assert s.wifi_join_payload("back\\slash") == "WIFI:S:back\\\\slash;T:nopass;;"


def test_wifi_join_payload_empty():
    assert s.wifi_join_payload("") == "WIFI:S:;T:nopass;;"
    assert s.wifi_join_payload(None) == "WIFI:S:;T:nopass;;"


def test_nmcli_is_online_only_full():
    assert s.nmcli_is_online("full") is True
    assert s.nmcli_is_online("none") is False
    assert s.nmcli_is_online("portal") is False     # captive portal != online
    assert s.nmcli_is_online("limited") is False
    assert s.nmcli_is_online("unknown") is False


def test_nmcli_is_online_tolerates_whitespace_and_case():
    assert s.nmcli_is_online("  full\n") is True
    assert s.nmcli_is_online("FULL") is True
    assert s.nmcli_is_online("") is False
    assert s.nmcli_is_online(None) is False


def test_ap_conn_finds_wireless_row():
    # Real shape: a hotspot (wireless) row alongside the wired uplink.
    text = ("NowPlaying-275-0000:802-11-wireless:wlan0\n"
            "netplan-eth0:802-3-ethernet:eth0\n")
    assert s.ap_conn_from_nmcli(text) == "NowPlaying-275-0000"


def test_ap_conn_no_wireless_row():
    text = "netplan-eth0:802-3-ethernet:eth0\n"
    assert s.ap_conn_from_nmcli(text) is None


def test_ap_conn_empty_or_none():
    assert s.ap_conn_from_nmcli("") is None
    assert s.ap_conn_from_nmcli("\n  \n") is None
    assert s.ap_conn_from_nmcli(None) is None


def test_ap_conn_handles_escaped_colon_in_name():
    # nmcli -t backslash-escapes a literal ':' inside the connection NAME.
    text = "my\\:hotspot:802-11-wireless:wlan0\n"
    assert s.ap_conn_from_nmcli(text) == "my:hotspot"


def test_parse_general_splits_state_and_connectivity():
    assert s.parse_general("connected:full\n") == ("connected", "full")
    assert s.parse_general("connecting:limited") == ("connecting", "limited")


def test_parse_general_missing_fields():
    assert s.parse_general("") == ("", "")
    assert s.parse_general("\n  \n") == ("", "")
    assert s.parse_general("connected") == ("connected", "")


def test_nm_phase_online_when_full():
    # full connectivity wins regardless of the STATE word.
    assert s.nm_phase("full", "connected") == s.PHASE_ONLINE
    assert s.nm_phase("full", "connecting") == s.PHASE_ONLINE


def test_nm_phase_connecting_during_handoff():
    # comitup tearing down the AP to join the chosen network.
    assert s.nm_phase("limited", "connecting") == s.PHASE_CONNECTING
    assert s.nm_phase("none", "disconnecting") == s.PHASE_CONNECTING
    assert s.nm_phase("none", "connecting (getting IP configuration)") == s.PHASE_CONNECTING


def test_nm_phase_setup_when_hotspot_or_idle():
    # hotspot up (wlan0 'connected' to the AP) but no internet, or fully idle.
    assert s.nm_phase("none", "connected") == s.PHASE_SETUP
    assert s.nm_phase("limited", "connected (site only)") == s.PHASE_SETUP
    assert s.nm_phase("none", "disconnected") == s.PHASE_SETUP
    assert s.nm_phase("", "") == s.PHASE_SETUP


def test_is_online_full_is_always_online():
    assert s.is_online("full", False, None) is True
    assert s.is_online("FULL", False, "ap") is True   # full wins over everything


def test_is_online_limited_trusted_on_client_wifi():
    # NM's false-negative: working wifi reported 'limited' ('connected (site only)').
    assert s.is_online("limited", False, "infrastructure") is True
    assert s.is_online("limited", False, "") is True          # empty mode != ap
    assert s.is_online("limited", True, None) is True         # ethernet uplink


def test_is_online_limited_on_hotspot_is_offline():
    # the comitup AP also reports 'limited' but must stay on the setup screen.
    assert s.is_online("limited", False, "ap") is False
    assert s.is_online("limited", False, "AP") is False
    assert s.is_online("limited", False, None) is False       # no wifi at all


def test_is_online_other_states_offline():
    for c in ("none", "portal", "unknown", "connecting", ""):
        assert s.is_online(c, False, "infrastructure") is False
        assert s.is_online(c, True, None) is False            # eth doesn't rescue non-limited


def test_has_ethernet():
    wired = ("kiwi-home:802-11-wireless:wlan0\n"
             "Wired connection 1:802-3-ethernet:eth0\n")
    assert s.has_ethernet(wired) is True
    assert s.has_ethernet("kiwi-home:802-11-wireless:wlan0\n") is False
    assert s.has_ethernet("") is False
    assert s.has_ethernet(None) is False


def test_is_client_wifi():
    # a real joined network is a client uplink; the comitup hotspot (mode 'ap')
    # and "no wifi at all" (None) are not.
    assert s.is_client_wifi("infrastructure") is True
    assert s.is_client_wifi("") is True          # unknown/blank mode != ap → treat as client
    assert s.is_client_wifi("ap") is False
    assert s.is_client_wifi(" AP ") is False
    assert s.is_client_wifi(None) is False


def test_net_icon_picks_uplink():
    # which status glyph the now-playing card shows for the active uplink.
    assert s.net_icon(has_eth=False, has_wifi=True) == "wifi"
    assert s.net_icon(has_eth=True, has_wifi=False) == "eth"
    assert s.net_icon(has_eth=True, has_wifi=True) == "eth"   # wired wins when both
    assert s.net_icon(has_eth=False, has_wifi=False) is None  # nothing to show


def test_should_probe_only_on_limited():
    # the HTTP-204 reachability probe runs only to disambiguate 'limited';
    # every other connectivity word is already decisive.
    assert s.should_probe("limited") is True
    assert s.should_probe(" LIMITED\n") is True
    for c in ("full", "none", "portal", "unknown", "", None):
        assert s.should_probe(c) is False


def test_net_glyph_marks_confirmed_outage():
    # reachable link → plain glyph; confirmed-down → the '-off' variant.
    assert s.net_glyph("wifi", reachable=True) == "wifi"
    assert s.net_glyph("eth", reachable=True) == "eth"
    assert s.net_glyph("wifi", reachable=False) == "wifi-off"
    assert s.net_glyph("eth", reachable=False) == "eth-off"


def test_net_glyph_none_uplink_is_never_decorated():
    # no uplink → no glyph, reachable or not (nothing to mark down).
    assert s.net_glyph(None, reachable=True) is None
    assert s.net_glyph(None, reachable=False) is None


def test_force_setup_truthy_values():
    for v in ("1", "true", "TRUE", "yes", "on", " on "):
        assert s.force_setup({"NP_FORCE_SETUP": v}) is True


def test_force_setup_falsy_and_absent():
    assert s.force_setup({}) is False
    assert s.force_setup({"NP_FORCE_SETUP": ""}) is False
    assert s.force_setup({"NP_FORCE_SETUP": "0"}) is False
    assert s.force_setup({"NP_FORCE_SETUP": "off"}) is False


if __name__ == "__main__":
    import sys
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"  ok  {fn.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL  {fn.__name__}: {e}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)
