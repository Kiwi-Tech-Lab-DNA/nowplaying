#!/usr/bin/env python3
"""Pure helpers for the appliance setup / WiFi-onboarding screen.

Deliberately dependency-free (no PIL/numpy/nmcli) — like np_progress — so the
QR-payload builder and the online/offline decision can be unit-tested on any
machine and shared by both np_display (rendering the setup card) and nowplaying
(the OFFLINE/ONLINE state machine).
"""

# Characters that must be backslash-escaped inside a WIFI: QR payload, so a
# scanner doesn't read them as field separators (the de-facto WiFi-QR spec).
_WIFI_SPECIAL = '\\;,:"'


def wifi_escape(text):
    """Backslash-escape the WiFi-QR metacharacters in an SSID."""
    out = []
    for ch in text or "":
        if ch in _WIFI_SPECIAL:
            out.append("\\")
        out.append(ch)
    return "".join(out)


def wifi_join_payload(ssid):
    """A 'join this open network' QR string — a phone that scans it auto-joins:

        WIFI:S:<ssid>;T:nopass;;

    T:nopass marks the AP as open (no password), matching the open-AP onboarding
    decision in the plan; the captive portal then pops for the real WiFi pick.
    """
    return f"WIFI:S:{wifi_escape(ssid)};T:nopass;;"


def nmcli_is_online(connectivity):
    """True when `nmcli -t -f CONNECTIVITY g` reports full connectivity.

    NetworkManager prints exactly one word: none / portal / limited / full /
    unknown. Only 'full' means the box can actually reach the internet to ID a
    song; anything else keeps it on the setup screen. (CONNECTIVITY, not STATE —
    STATE reads 'connected' even behind a captive portal.)
    """
    return (connectivity or "").strip().lower() == "full"


def is_client_wifi(wifi_mode):
    """True when an active wifi connection is a real joined network (a client
    uplink) rather than the comitup onboarding hotspot. `wifi_mode` is the active
    802-11-wireless connection's mode ('infrastructure' joined, 'ap' hotspot), or
    None when no wifi is up. An unknown/blank mode is treated as a client (not the
    AP). Pure/testable — the single source of truth for the mode!='ap' test used
    by both is_online and the uplink-glyph picker."""
    return wifi_mode is not None and (wifi_mode or "").strip().lower() != "ap"


def is_online(connectivity, has_eth, wifi_mode):
    """Decide 'run the now-playing loop' from NM connectivity + uplink shape.

    NetworkManager's CONNECTIVITY is the signal, but its check is unreliable: a
    perfectly working wifi often reports 'limited' ('connected (site only)')
    because NM's own probe failed even though the box can reach the internet —
    requiring 'full' would wrongly bounce a connected box back to the setup QR.

      full     -> online.
      limited  -> trust it ONLY on a real uplink: ethernet, or a CLIENT-mode wifi
                  (mode != 'ap'). The comitup hotspot is also 'limited' (a network
                  with no upstream) but its wifi is mode 'ap' -> stays offline.
      else     -> offline (none / portal / unknown / connecting).

    `wifi_mode` is the active 802-11-wireless connection's mode ('ap' for the
    hotspot, 'infrastructure' for a joined network), or None when no wifi is up.
    """
    c = (connectivity or "").strip().lower()
    if c == "full":
        return True
    if c == "limited":
        if has_eth:
            return True
        return is_client_wifi(wifi_mode)
    return False


def has_ethernet(active_text):
    """True if an active connection is wired (802-3-ethernet). Input is
    `nmcli -t -f NAME,TYPE,DEVICE connection show --active`. Pure/testable."""
    for line in (active_text or "").splitlines():
        if not line.strip():
            continue
        f = _split_terse(line)
        if len(f) >= 2 and f[1] == "802-3-ethernet":
            return True
    return False


def _split_terse(line):
    """Split one `nmcli -t` line into fields. Terse mode joins fields with ':'
    and backslash-escapes any literal ':' or '\\' inside a field, so a plain
    split(':') would corrupt names containing colons."""
    fields, cur, esc = [], [], False
    for ch in line:
        if esc:
            cur.append(ch)
            esc = False
        elif ch == "\\":
            esc = True
        elif ch == ":":
            fields.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    fields.append("".join(cur))
    return fields


def ap_conn_from_nmcli(text):
    """Given the output of `nmcli -t -f NAME,TYPE,DEVICE connection show --active`,
    return the NAME of the active wireless connection (TYPE 802-11-wireless) —
    that's the comitup hotspot when the box is offline — or None.

    Pure (just string parsing) so it's unit-testable without NetworkManager.
    """
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        f = _split_terse(line)
        if len(f) >= 2 and f[1] == "802-11-wireless":
            return f[0]
    return None


# Onboarding phases the panel renders during setup. SETUP shows the join-me QR;
# CONNECTING shows the "joining your WiFi…" card after the portal submits creds;
# ONLINE means the now-playing loop can take over.
PHASE_SETUP = "setup"
PHASE_CONNECTING = "connecting"
PHASE_ONLINE = "online"


def net_icon(has_eth, has_wifi):
    """Which uplink glyph the now-playing card shows: 'eth', 'wifi', or None.

    The card only renders while online, so this is really 'which kind of uplink
    is carrying us'. Ethernet wins when both are up (a wired box is wired even if
    the radio is also associated). None means no active uplink → draw nothing.
    Pure (booleans in, string out) so it's unit-testable without NetworkManager.
    """
    if has_eth:
        return "eth"
    if has_wifi:
        return "wifi"
    return None


def should_probe(connectivity):
    """True only when NM connectivity is 'limited' — the lone ambiguous state.

    'full' (online) and 'none'/'portal'/'unknown' (offline) are already decisive,
    so the active HTTP-204 reachability probe is wasted on them; it runs only to
    disambiguate 'limited' (a working wifi NM mis-reported vs. a real ISP outage).
    Pure, so the probe-scoping rule is unit-testable without nmcli."""
    return (connectivity or "").strip().lower() == "limited"


def net_glyph(kind, reachable):
    """Decorate an uplink glyph key with the confirmed-outage variant.

    `kind` is net_icon's output ('eth'|'wifi'|None). When the internet is
    confirmed unreachable (reachable=False) and an uplink exists, return the
    '-off' variant ('wifi-off'/'eth-off') the card renders dimmed/slashed.
    A reachable link, or no link at all (None), is unchanged. Pure (the probe
    I/O and its debounce live in nowplaying) so the down-state mapping is
    unit-testable."""
    if kind is None or reachable:
        return kind
    return kind + "-off"


def parse_general(text):
    """Parse one line of `nmcli -t -f STATE,CONNECTIVITY g` into
    (state, connectivity), e.g. 'connected:full' -> ('connected', 'full').
    Empty strings on a missing field. Pure, so it's unit-testable."""
    line = next((l for l in (text or "").splitlines() if l.strip()), "")
    f = _split_terse(line)
    state = f[0] if len(f) > 0 else ""
    conn = f[1] if len(f) > 1 else ""
    return state, conn


def nm_phase(connectivity, state):
    """Map NetworkManager's general status to an onboarding PHASE.

    `connectivity` is the CONNECTIVITY word (none/portal/limited/full); `state`
    is the global STATE word (disconnected/connecting/connected/…). Full
    connectivity wins (ONLINE). Otherwise a device mid-handoff — STATE
    'connecting' or 'disconnecting' (comitup tearing down the AP to join the
    chosen network) — is CONNECTING. Everything else (hotspot up, or idle) is
    SETUP, so the QR stays shown until the user actually submits creds.
    """
    if nmcli_is_online(connectivity):
        return PHASE_ONLINE
    s = (state or "").strip().lower()
    if s.startswith("connecting") or s.startswith("disconnecting"):
        return PHASE_CONNECTING
    return PHASE_SETUP


_TRUE = {"1", "true", "yes", "on"}


def force_setup(environ):
    """NP_FORCE_SETUP override: pin the OFFLINE/setup screen regardless of real
    connectivity, so the setup card can be previewed on the panel without any
    networking. `environ` is os.environ (or any mapping) — kept a parameter so
    this stays pure and testable.
    """
    return (environ.get("NP_FORCE_SETUP") or "").strip().lower() in _TRUE
