"""API client for Solar of Things (solar.siseli.com).

Authentication strategy
─────────────────────────────────────────────────────────────────────────────
The Siseli portal uses a dual-token system.  Login requires the IOT Open
Platform signing scheme discovered via JS bundle analysis (umi.js):

  Endpoint : POST https://test.solar.siseli.com/apis/login/account
  Signed   : yes — IOT-Open-AppID, IOT-Open-Nonce, IOT-Open-Body-Hash,
                    IOT-Open-Sign headers

Signing algorithm (reverse-engineered from portal umi.js):
  1. Build a dict of signing headers:
       {"IOT-Open-AppID": appId,
        "IOT-Open-Body-Hash": sha256(body_bytes).lower(),
        "IOT-Open-Nonce": random_32_char_hex}
  2. Sort keys alphabetically, join as k1=v1&k2=v2 (no URL-encoding).
  3. base64-encode the resulting string.
  4. HMAC-SHA256(b64_str, decrypted_app_secret)  [bytes result]
  5. MD5(hmac_bytes).hexdigest()  → IOT-Open-Sign value

App secret decryption (qe() in umi.js):
  key = MD5(appId).lower()[:16]  treated as ASCII bytes  (16 bytes = AES-128)
  iv  = MD5(appId).lower()[16:]  treated as ASCII bytes  (16 bytes)
  AES-128-CBC-ZeroPadding decrypt of base64(encrypted_secret)

After successful login the server returns an accessToken (used as
IOT-Token header for data requests) and a refreshToken.

This class supports three auth modes, tried in priority order:

  1. User-ID + password  (recommended)
     • Call login() at startup → stores both tokens in memory.
     • _ensure_token_valid() checks expiry before every API call and
       proactively refreshes (TOKEN_REFRESH_LEAD_SECONDS = 5 min before
       expiry, mirroring the portal JS behaviour).
     • If refresh fails, raises TokenExpiredError so the HA integration
       can trigger a re-auth flow.

  2. Token-pair (accessToken + refreshToken) without password
     • User pastes both tokens from DevTools.
     • Same proactive-refresh logic; re-auth needed when refreshToken
       expires.

  3. Legacy IOT-token only (backwards compatibility)
     • No refresh possible; raises TokenExpiredError on 401 so HA can
       prompt the user to re-enter a fresh token.

Usage in Home Assistant
─────────────────────────────────────────────────────────────────────────────
  api = SolarOfThingsAPI(
      user_id="myaccount",
      password="secret",          # or omit and pass iot_token=
      time_zone="Asia/Manila",
      on_token_refreshed=_save_tokens_callback,
  )
  await hass.async_add_executor_job(api.login)
  data = await hass.async_add_executor_job(api.fetch_latest_data, device_id)
"""
from __future__ import annotations

import base64
import hashlib
import hmac as _hmac
import json
import logging
import os
import threading
from datetime import datetime, timezone, timedelta
from typing import Any, Callable

import requests

try:
    from Crypto.Cipher import AES as _AES
    _CRYPTO_AVAILABLE = True
except ImportError:
    _CRYPTO_AVAILABLE = False

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]

from .const import (
    API_BASE_URL,
    API_AUTH_BASE_URL,
    API_LOGIN,
    API_REFRESH_TOKEN as API_REFRESH_TOKEN_ENDPOINT,
    API_TIME_SERIES,
    API_MONTHLY_SUMMARY,
    API_SUMMARY_MONTHLY,
    API_SUMMARY_TOTAL,
    SUMMARY_CATEGORY,
    API_DEVICE_LIST,
    API_STATION_LIST,
    API_SETTINGS_GET,
    API_SETTINGS_SET,
    API_ENERGY_FLOW,
    ENERGY_FLOW_RULES,
    REALTIME_PROBE_KEYS,
    SETTING_KEY_ALIASES,
    IOT_APP_ID,
    IOT_APP_SECRET_ENC,
    TOKEN_REFRESH_LEAD_SECONDS,
)

_LOGGER = logging.getLogger(__name__)

_DEFAULT_TZ = "Asia/Manila"


# ──────────────────────────────────────────────────────────────────────────────
# Custom exceptions
# ──────────────────────────────────────────────────────────────────────────────

class TokenExpiredError(Exception):
    """Raised when the access token has expired and cannot be refreshed.

    The HA integration should catch this and call
    config_entry.async_start_reauth() so the user can re-enter credentials.
    """


class AuthenticationError(Exception):
    """Raised when login credentials are rejected by the server."""


class EnergyFlowRuleNotConfiguredError(RuntimeError):
    """Raised when the portal returns code 70132 ("Energy flow rule not exists").

    This means the device's *account* has no energy-flow rule configured on
    the portal side — a per-device setup step on solar.siseli.com, not
    something this integration can fix by mapping a different field. Reported
    in issue #21: without this, the fallback failing this way looked
    identical to "no data returned", so a device in this state got no
    sensors and no warning either.
    """


# ──────────────────────────────────────────────────────────────────────────────
# Signing helpers  (reverse-engineered from portal umi.js)
# ──────────────────────────────────────────────────────────────────────────────

def _decrypt_app_secret(app_id: str, encrypted_b64: str) -> str:
    """AES-128-CBC decrypt the embedded app secret.

    Key derivation mirrors the portal qe() function:
      key = MD5(app_id).lower()[:16]  as ASCII bytes
      iv  = MD5(app_id).lower()[16:]  as ASCII bytes
    The ciphertext is the base64-decoded encrypted_b64 value.
    """
    if not _CRYPTO_AVAILABLE:
        raise RuntimeError(
            "pycryptodome is not installed. "
            "Add 'pycryptodome' to the integration requirements."
        )
    md5_hex = hashlib.md5(app_id.encode("utf-8")).hexdigest()
    key = md5_hex[:16].encode("ascii")   # 16 bytes — AES-128
    iv  = md5_hex[16:].encode("ascii")   # 16 bytes — CBC IV
    ciphertext = base64.b64decode(encrypted_b64)
    cipher = _AES.new(key, _AES.MODE_CBC, iv)
    plaintext = cipher.decrypt(ciphertext).rstrip(b"\x00")
    return plaintext.decode("utf-8")


def _compute_iot_sign(app_id: str, nonce: str, body_hash: str, secret: str) -> str:
    """Compute the IOT-Open-Sign header value.

    Algorithm (Ye() in portal umi.js):
      1. Sort signing headers alphabetically by key.
      2. qs.stringify → "IOT-Open-AppID=X&IOT-Open-Body-Hash=Y&IOT-Open-Nonce=Z"
      3. Base64-encode the qs string.
      4. HMAC-SHA256(b64_qs, secret) → raw bytes.
      5. MD5(hmac_bytes).hexdigest() → sign value.
    """
    sign_headers = {
        "IOT-Open-AppID": app_id,
        "IOT-Open-Body-Hash": body_hash,
        "IOT-Open-Nonce": nonce,
    }
    qs_str = "&".join(f"{k}={sign_headers[k]}" for k in sorted(sign_headers.keys()))
    b64_qs = base64.b64encode(qs_str.encode("utf-8")).decode("ascii")
    hmac_bytes = _hmac.new(secret.encode("utf-8"), b64_qs.encode("utf-8"), hashlib.sha256).digest()
    return hashlib.md5(hmac_bytes).hexdigest()


def _make_signed_headers(body_bytes: bytes, extra: dict[str, str] | None = None) -> dict[str, str]:
    """Build the complete set of IOT Open Platform signed request headers.

    Returns headers suitable for POST to API_AUTH_BASE_URL endpoints.
    """
    secret = _decrypt_app_secret(IOT_APP_ID, IOT_APP_SECRET_ENC)
    nonce = os.urandom(16).hex()          # 32-char hex nonce
    body_hash = hashlib.sha256(body_bytes).hexdigest()
    sign = _compute_iot_sign(IOT_APP_ID, nonce, body_hash, secret)

    headers: dict[str, str] = {
        "Accept": "application/json",
        "Content-Type": "application/json; charset=utf-8",
        "Origin": "https://solar.siseli.com",
        "Referer": "https://solar.siseli.com/",
        "IOT-Open-AppID": IOT_APP_ID,
        "IOT-Open-Nonce": nonce,
        "IOT-Open-Body-Hash": body_hash,
        "IOT-Open-Sign": sign,
    }
    if extra:
        headers.update(extra)
    return headers


# ──────────────────────────────────────────────────────────────────────────────
# Helper: parse Siseli ISO expiry strings safely
# ──────────────────────────────────────────────────────────────────────────────

def _parse_expiry(value: str | None) -> datetime | None:
    """Return an aware UTC datetime from an ISO-8601 string, or None."""
    if not value:
        return None
    try:
        # Python 3.7+ fromisoformat doesn't handle trailing 'Z'
        cleaned = value.replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None




def _parse_sample_time(value: str) -> datetime | None:
    """Parse an API sample timestamp ("...Z" or ISO with offset)."""
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


# ──────────────────────────────────────────────────────────────────────────────
# Energy-flow fallback mapping
# ──────────────────────────────────────────────────────────────────────────────

def _coerce_number(value: Any) -> float | None:
    """Best-effort conversion of an API field value to a float.

    The energy-flow payload has only been observed second-hand (issue #7), so
    accept every shape this portal is known to use elsewhere: a bare number, a
    numeric string, a latest-wins list (as the time-series endpoint returns), or
    a {"value": ...} wrapper.  Anything unrecognised yields None so the caller
    leaves the sensor untouched instead of publishing a garbage reading.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return float(text)
        except ValueError:
            return None
    if isinstance(value, list):
        for item in reversed(value):
            number = _coerce_number(item)
            if number is not None:
                return number
        return None
    if isinstance(value, dict):
        for key in ("value", "val", "latest"):
            if key in value:
                return _coerce_number(value[key])
    return None


# Power unit tags the energy-flow payload attaches to a field, and the factor
# that converts each into W (the unit every power sensor declares).
_POWER_UNIT_SCALE: dict[str, float] = {"w": 1.0, "kw": 1000.0}

# Energy-flow keys whose unit tag gives the time-series acOutputActivePower
# unit, in priority order (#42: JC-5052 tags only outputActivePower /
# loadActivePower, both "W").
_AC_OUTPUT_UNIT_KEYS: tuple[str, ...] = (
    "acOutputActivePower",
    "outputActivePower",
    "loadActivePower",
)


def _scaled_number(raw: Any, scale: float | None) -> float | None:
    """Coerce one energy-flow field and convert it into the sensor's unit.

    A W/kW ``unit`` tag on the field itself always wins over the rule's
    table scale — several models ship the same key in different units (#24),
    and the payload's own tag is the only thing that is never wrong about it.
    ``scale=None`` marks a rule that is ONLY safe with such a tag: an untagged
    value is skipped rather than guessed.
    """
    number = _coerce_number(raw)
    if number is None:
        return None
    unit = raw.get("unit") if isinstance(raw, dict) else None
    if isinstance(unit, str) and unit.strip().lower() in _POWER_UNIT_SCALE:
        return number * _POWER_UNIT_SCALE[unit.strip().lower()]
    if scale is None:
        return None
    return number * scale


def _flatten_flow_cards(payload: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    """Merge the per-flow summary cards into the flat ``fields`` mapping.

    Some firmware (EASUN RWB1-04, #35) only reports PV power on the
    ``pvPanelFlow`` card — {"key": "generationPower", "value": {"unit": "kW",
    "value": 0.356}} — and never in ``deviceAttributeState.fields``.  Cards
    only fill keys the flat mapping lacks.
    """
    merged = dict(fields)
    for card_name, card in payload.items():
        if not card_name.endswith("Flow") or not isinstance(card, dict):
            continue
        value = card.get("value")
        if not isinstance(value, dict):
            continue
        key = card.get("key") or value.get("key")
        if isinstance(key, str) and key and merged.get(key) is None:
            merged[key] = value
    return merged


# Station-summary property keys holding monthly load consumption.  Listed in
# the owner's station summary (kWh); published only when the portal flags the
# month as a real value, so stations that don't record it read unknown.
MONTHLY_CONSUMPTION_KEYS: tuple[str, ...] = ("consumeElectricityQuantity",)


def _describe_summary_properties(data: Any, month_key: str) -> list[str]:
    """One "key [unit] value (real|padded)" entry per property, for debug logs."""
    payload = data.get("data") if isinstance(data, dict) else None
    props = payload.get("properties") if isinstance(payload, dict) else None
    out: list[str] = []
    for item in props if isinstance(props, list) else []:
        prop = item.get("property") if isinstance(item, dict) else None
        if not isinstance(prop, dict):
            continue
        point = next(
            (
                p for p in item.get("timePoints") or []
                if isinstance(p, dict) and p.get("time") == month_key
            ),
            {},
        )
        real = "real" if point.get("isRealValue") is not False else "padded"
        out.append(
            f"{prop.get('key')} [{prop.get('unit')}] {point.get('value')} ({real})"
        )
    return out


def parse_monthly_summary(data: Any, month_key: str) -> dict[str, float]:
    """Return {propertyKey: value} for *month_key* from a yearly summary.

    Real shape (owner's Sumry stations, 2026-10-15)::

        data.properties[] = {
            "property": {"key": "pvGeneratedEnergy", "unit": "kWh", ...},
            "timePoints": [{"time": "2026-10", "value": 49.839,
                            "isRealValue": true}, ...],
        }

    Points flagged ``isRealValue: false`` are skipped: the portal pads empty
    months, and metrics a station never records, with value 0, and
    publishing those as 0 kWh is what left every Monthly sensor at 0.
    Pure function, no I/O.
    """
    payload = data.get("data") if isinstance(data, dict) else None
    props = payload.get("properties") if isinstance(payload, dict) else None
    result: dict[str, float] = {}
    for item in props if isinstance(props, list) else []:
        if not isinstance(item, dict):
            continue
        prop = item.get("property")
        key = prop.get("key") if isinstance(prop, dict) else None
        points = item.get("timePoints")
        if not isinstance(key, str) or not isinstance(points, list):
            continue
        for point in points:
            if not isinstance(point, dict) or point.get("time") != month_key:
                continue
            if point.get("isRealValue") is not False:
                number = _coerce_number(point.get("value"))
                if number is not None:
                    result[key] = number
            break
    return result


def map_energy_flow_fields(fields: Any) -> dict[str, float]:
    """Translate an energy-flow ``fields`` mapping into canonical sensor keys.

    Pure function: no network access and no instance state, so it can be tested
    directly.  Applies ENERGY_FLOW_RULES in declaration order and returns only
    the keys it could actually resolve — the caller merges the result without
    clobbering better data from the time-series endpoint.
    """
    if not isinstance(fields, dict) or not fields:
        return {}

    mapped: dict[str, float] = {}

    for canonical, rules in ENERGY_FLOW_RULES.items():
        for mode, sources, scale in rules:
            if mode in ("sum", "clamp_pos", "clamp_neg"):
                values = [
                    number
                    for source in sources
                    if (number := _scaled_number(fields.get(source), scale)) is not None
                ]
                if values:
                    total = sum(values)
                    if mode == "clamp_pos":
                        # Positive/export half of a signed field (e.g. mains
                        # power going positive = feeding back to the grid).
                        total = max(0.0, total)
                    elif mode == "clamp_neg":
                        # Negative/import half of the same signed field,
                        # flipped positive for display (e.g. mains power
                        # going negative = drawing from the grid).
                        total = max(0.0, -total)
                    mapped[canonical] = total
            else:  # "first" — first present source field wins
                for source in sources:
                    number = _scaled_number(fields.get(source), scale)
                    if number is not None:
                        mapped[canonical] = number
                        break
            if canonical in mapped:
                break

    return mapped


def split_pv_strings(fields: Any) -> dict[str, float]:
    """Per-string PV readings for dual-MPPT firmware that names MPPT1 ``pv*``.

    Datouboss HPVINV04 (#22, #51) reports MPPT1 as ``pvVoltage`` / ``pvPower``
    (no "1") and MPPT2 as ``pv2Voltage`` / ``pv2Power``.  Its time-series
    ``pvPower`` therefore feeds PV Input Power with MPPT1 only (the HPVINV02
    alias from #13, where ``pvPower`` is the device total).

    Returns:
      * ``pvInputVoltage`` / ``pv2InputVoltage`` when ``pv2Voltage`` is present
        and both are tagged V.  Requiring pv2Voltage keeps single-string models
        (Manyi #49, Gospower #41: ``pvVoltage`` only) unchanged.
      * ``pv1InputPower`` / ``pv2InputPower`` / ``pvInputPower`` only when the
        device's own aggregate confirms the split: tagged ``generationPower``
        equals ``pvPower + pv2Power`` (within 2 % or 10 W).  That check is what
        tells "pvPower = MPPT1" apart from "pvPower = total", so a device where
        pvPower is already the total is never double-counted.

    Pure function, no I/O.  Empty dict when nothing is confirmed.
    """
    if not isinstance(fields, dict):
        return {}
    out: dict[str, float] = {}

    def _volts(key: str) -> float | None:
        raw = fields.get(key)
        tag = raw.get("unit") if isinstance(raw, dict) else None
        if not (isinstance(tag, str) and tag.strip().lower() == "v"):
            return None
        return _coerce_number(raw)

    v1, v2 = _volts("pvVoltage"), _volts("pv2Voltage")
    if v1 is not None and v2 is not None:
        out["pvInputVoltage"] = v1
        out["pv2InputVoltage"] = v2

    p1 = _scaled_number(fields.get("pvPower"), None)
    p2 = _scaled_number(fields.get("pv2Power"), None)
    total = _scaled_number(fields.get("generationPower"), None)
    if p1 is not None and p2 is not None and total is not None:
        if abs(total - (p1 + p2)) <= max(10.0, 0.02 * abs(total)):
            out["pv1InputPower"] = p1
            out["pv2InputPower"] = p2
            out["pvInputPower"] = p1 + p2
    return out


def sum_real_points(data: Any, prop_key: str) -> float | None:
    """Sum every real (``isRealValue`` not false) point of one summary property.

    Used for lifetime totals from the per-year "total" summary.  None when the
    property is absent or has no real point, so a padded series reads unknown.
    """
    payload = data.get("data") if isinstance(data, dict) else None
    props = payload.get("properties") if isinstance(payload, dict) else None
    for item in props if isinstance(props, list) else []:
        prop = item.get("property") if isinstance(item, dict) else None
        if not isinstance(prop, dict) or prop.get("key") != prop_key:
            continue
        values = [
            n for p in item.get("timePoints") or []
            if isinstance(p, dict) and p.get("isRealValue") is not False
            and (n := _coerce_number(p.get("value"))) is not None
        ]
        return sum(values) if values else None
    return None


def resolve_setting_key(settings: Any, canonical: str) -> str | None:
    """Return whichever alias of `canonical` is actually present in `settings`.

    `settings` is the raw {settingKey: settingObject} dict from
    get_device_settings(). Pure function: no network access, no instance
    state, so read (current value) and write (which key to send) always agree
    on the exact same resolution.

    Returns None when the device's writable-config listing doesn't expose any
    known alias of this setting at all (issue #18: a FCHAO inverter doesn't
    expose batteryChargeLimit / batteryDischargeLimit / gridChargeLimit under
    ANY known name) — callers use this to report the entity unavailable
    rather than send a write that is guaranteed to fail with
    code=70134 "Config attribute not exists".
    """
    if not isinstance(settings, dict):
        return None
    for candidate in SETTING_KEY_ALIASES.get(canonical, (canonical,)):
        if candidate in settings:
            return candidate
    return None


def has_realtime_values(values: Any) -> bool:
    """Return True if any canonical realtime key carries a usable number."""
    if not isinstance(values, dict):
        return False
    return any(
        _coerce_number(values.get(key)) is not None for key in REALTIME_PROBE_KEYS
    )


def missing_realtime_keys(values: Any) -> list[str]:
    """Return the canonical realtime keys that carry no usable number."""
    if not isinstance(values, dict):
        return list(REALTIME_PROBE_KEYS)
    return [
        key for key in REALTIME_PROBE_KEYS if _coerce_number(values.get(key)) is None
    ]


# ──────────────────────────────────────────────────────────────────────────────
# Main API client
# ──────────────────────────────────────────────────────────────────────────────

class SolarOfThingsAPI:
    """Solar of Things API wrapper with automatic token refresh.

    Parameters
    ----------
    user_id:            Siseli portal login account / user-ID (preferred auth method).
    password:           Siseli portal password.
    iot_token:          Legacy/manual IOT-Token (used when user_id/password absent).
    refresh_token:      Stored refresh token (persisted between HA restarts).
    access_token_expires: ISO-8601 string of current access-token expiry.
    refresh_token_expires: ISO-8601 string of current refresh-token expiry.
    time_zone:          IOT-Time-Zone header value.
    on_token_refreshed: Optional callback(access_token, refresh_token,
                        access_expires_iso, refresh_expires_iso) called after
                        every successful token refresh so the HA entry can
                        persist the new tokens without restarting.
    """

    def __init__(
        self,
        *,
        user_id: str | None = None,
        password: str | None = None,
        iot_token: str | None = None,
        refresh_token: str | None = None,
        access_token_expires: str | None = None,
        refresh_token_expires: str | None = None,
        time_zone: str | None = None,
        on_token_refreshed: Callable[[str, str, str, str], None] | None = None,
    ) -> None:
        self._user_id = user_id
        self._password = password
        self._time_zone = time_zone or _DEFAULT_TZ
        self._on_token_refreshed = on_token_refreshed

        # Token state
        self._access_token: str = iot_token or ""
        self._refresh_token: str = refresh_token or ""
        self._access_expires: datetime | None = _parse_expiry(access_token_expires)
        self._refresh_expires: datetime | None = _parse_expiry(refresh_token_expires)

        # Thread-safety for concurrent refresh calls
        self._refresh_lock = threading.Lock()

        # Per-device W-per-unit factor for the time-series acOutputActivePower,
        # learned once from the energy-flow payload's own unit tag (#42).
        self._ac_output_scale: dict[str, float] = {}
        # Per-device W factor for time-series pvInputPower / pv2InputPower (#70).
        self._pv_power_scale: dict[str, float] = {}
        # Devices whose portal has no energy-flow rule (code 70132): skip the
        # per-poll extras fetch for them instead of failing every 5 minutes.
        self._no_energy_flow: set[str] = set()
        # Devices whose energy-flow payload carried none of the extra fields
        # (#41) — checked once, then never re-fetched for extras.
        self._no_extras: set[str] = set()
        # Fields from the most recent energy-flow fetch per device, so one
        # poll never fetches it twice (unit lookup + extras).
        self._flow_cache: dict[str, dict[str, Any]] = {}
        #: Newest sample timestamp seen per device, taken from the response itself.
        self._sample_times: dict[str, str] = {}

        # Determine auth mode
        if user_id and password:
            self._auth_mode = "password"
        elif iot_token and refresh_token:
            self._auth_mode = "token_pair"
        elif iot_token:
            self._auth_mode = "legacy"
        else:
            raise ValueError("Provide either (user_id + password) or iot_token.")

        # HTTP session (headers updated after every token refresh)
        self.session = requests.Session()
        self._apply_token_headers()

    # ─── Session headers ───────────────────────────────────────────────────────

    def _apply_token_headers(self) -> None:
        """Write the current access token into the session headers."""
        self.session.headers.update(
            {
                "Accept": "application/json",
                "Content-Type": "application/json; charset=utf-8",
                "IOT-Token": self._access_token,
                "IOT-Time-Zone": self._time_zone,
                "Origin": "https://solar.siseli.com",
                "Referer": "https://solar.siseli.com/",
                # Keep this version in sync with manifest.json on each release.
                "User-Agent": (
                    "HomeAssistant-SolarOfThings/2.5.0 "
                    "(+https://github.com/Conexo-Casa/solar-of-things-ha)"
                ),
            }
        )

    # ─── Public auth helpers ───────────────────────────────────────────────────

    def login(self) -> None:
        """Authenticate with user-ID + password and store the resulting tokens.

        Uses the IOT Open Platform signed request format discovered from the
        portal JS bundle.  The login endpoint is:
          POST https://solar.siseli.com/apis/login/account

        The password is sent as MD5(plaintext_password) lowercase hex — this
        is how the portal processes it before transmitting.

        Raises AuthenticationError on bad credentials, or requests.RequestException
        on network failure.  Safe to call from a background thread.
        """
        if self._auth_mode not in ("password",):
            raise RuntimeError("login() requires user_id + password auth mode.")

        _LOGGER.debug("SolarOfThings: logging in as %s", self._user_id)

        # The Siseli portal transmits the password as MD5(plaintext) lowercase hex —
        # the server rejects plaintext with error code 7.  This is a protocol
        # requirement of the upstream API, not a choice we can change.  The hash
        # is sent over HTTPS, so the transport layer provides confidentiality.
        # CodeQL alert suppressed: MD5 use here is non-cryptographic (protocol-mandated
        # pre-hashing by the upstream service), not used for storage or key derivation.
        password_md5 = hashlib.md5(self._password.encode("utf-8")).hexdigest()  # noqa: S324
        payload = {
            "account": self._user_id,
            "password": password_md5,
        }
        body_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")

        headers = _make_signed_headers(body_bytes)

        resp = requests.post(
            f"{API_AUTH_BASE_URL}{API_LOGIN}",
            data=body_bytes,
            headers=headers,
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()

        if data.get("code") not in (0, None, "0"):
            msg = data.get("message") or data.get("msg") or str(data)
            raise AuthenticationError(f"Login failed: {msg}")

        self._store_tokens(data.get("data") or data)

    def refresh_access_token(self) -> None:
        """Use the stored refresh token to obtain a new access token.

        Uses the IOT Open Platform signed request format and includes both
        accessToken and refreshToken in the request body as required by
        /apis/login/refresh/access/token.

        Raises TokenExpiredError if the refresh token is also expired or invalid.
        """
        if not self._refresh_token or not self._access_token:
            raise TokenExpiredError("No access/refresh token pair available.")

        _LOGGER.debug("SolarOfThings: refreshing access token")

        payload = {
            "accessToken": self._access_token,
            "refreshToken": self._refresh_token,
        }
        body_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        headers = _make_signed_headers(body_bytes)

        resp = requests.post(
            f"{API_AUTH_BASE_URL}{API_REFRESH_TOKEN_ENDPOINT}",
            data=body_bytes,
            headers=headers,
            timeout=30,
        )

        if resp.status_code in (401, 403):
            raise TokenExpiredError("Refresh token rejected by server (expired or invalid).")

        resp.raise_for_status()
        data = resp.json()

        if data.get("code") not in (0, None, "0"):
            raise TokenExpiredError(
                f"Refresh failed: code={data.get('code')} message={data.get('message')}"
            )

        self._store_tokens(data.get("data") or data)

    # ─── Internal token management ─────────────────────────────────────────────

    def _store_tokens(self, payload: dict[str, Any]) -> None:
        """Extract tokens from a login/refresh response payload and persist them."""
        access = (
            payload.get("accessToken")
            or payload.get("iotToken")
            or payload.get("token")
            or ""
        )
        refresh = payload.get("refreshToken") or ""
        access_exp = (
            payload.get("accessTokenWillExpiredAt")
            or payload.get("accessTokenExpiredAt")
            or ""
        )
        refresh_exp = (
            payload.get("refreshTokenWillExpiredAt")
            or payload.get("refreshTokenExpiredAt")
            or ""
        )

        if not access:
            raise AuthenticationError(
                f"Login/refresh response did not contain an access token. "
                f"Keys received: {list(payload.keys())}"
            )

        self._access_token = access
        self._refresh_token = refresh
        self._access_expires = _parse_expiry(access_exp)
        self._refresh_expires = _parse_expiry(refresh_exp)

        # Update session header immediately
        self._apply_token_headers()

        _LOGGER.debug(
            "SolarOfThings: token updated, expires=%s",
            self._access_expires.isoformat() if self._access_expires else "unknown",
        )

        # Notify the HA integration so it can persist the new token state
        if self._on_token_refreshed:
            try:
                self._on_token_refreshed(
                    self._access_token,
                    self._refresh_token,
                    self._access_expires.isoformat() if self._access_expires else "",
                    self._refresh_expires.isoformat() if self._refresh_expires else "",
                )
            except Exception as cb_err:  # pragma: no cover
                _LOGGER.warning("Token-refresh callback raised: %s", cb_err)

    def _token_needs_refresh(self) -> bool:
        """Return True if the access token is absent or about to expire."""
        if not self._access_token:
            return True
        if self._access_expires is None:
            # Unknown expiry: only refresh if we already have a refresh token
            return bool(self._refresh_token)
        lead = timedelta(seconds=TOKEN_REFRESH_LEAD_SECONDS)
        return datetime.now(timezone.utc) >= (self._access_expires - lead)

    def _ensure_token_valid(self) -> None:
        """Proactively refresh the access token if needed.

        Thread-safe: uses a lock so parallel coordinator updates don't
        trigger multiple simultaneous refresh calls.

        Raises TokenExpiredError when all refresh strategies are exhausted.
        """
        if not self._token_needs_refresh():
            return

        with self._refresh_lock:
            # Double-check inside the lock (another thread may have refreshed)
            if not self._token_needs_refresh():
                return

            _LOGGER.info("SolarOfThings: access token expiring; attempting refresh")

            # Strategy 1: use refresh token
            if self._refresh_token and self._access_token:
                try:
                    self.refresh_access_token()
                    return
                except TokenExpiredError as err:
                    _LOGGER.warning(
                        "SolarOfThings: refresh token expired/invalid (%s); "
                        "attempting re-login",
                        err,
                    )
                except Exception as err:
                    _LOGGER.warning(
                        "SolarOfThings: token refresh request failed (%s); "
                        "falling back to re-login",
                        err,
                    )

            # Strategy 2: re-login with stored credentials
            if self._auth_mode == "password" and self._user_id and self._password:
                try:
                    self.login()
                    return
                except AuthenticationError as err:
                    raise TokenExpiredError(
                        f"Re-login failed (credentials rejected): {err}"
                    ) from err
                except Exception as err:
                    _LOGGER.warning(
                        "SolarOfThings: re-login failed due to transient/network error "
                        "(will retry on next poll): %s",
                        err,
                    )
                    raise

            # Strategy 3: nothing left — tell HA to trigger re-auth
            raise TokenExpiredError(
                "Access token expired and no refresh strategy succeeded. "
                "Please re-authenticate in Home Assistant."
            )

    # ─── Internal HTTP helper ──────────────────────────────────────────────────

    @staticmethod
    def _is_token_error_payload(data: Any) -> bool:
        """Return True if a JSON response payload indicates an expired/invalid token."""
        return isinstance(data, dict) and data.get("code") in (8, "8")

    def _force_refresh_or_relogin(self) -> None:
        """Force an immediate token refresh or full re-login after a 401 or code=8."""
        self._access_expires = None
        self._ensure_token_valid()

    def _post(self, path: str, payload: dict[str, Any], *, timeout: int = 30) -> dict[str, Any]:
        """Perform a POST to a data endpoint, automatically refreshing the token on 401 or code=8.

        On second 401 / code=8 (after refresh) raises TokenExpiredError.
        Uses API_BASE_URL (solar.siseli.com) — not the auth base URL.
        """
        self._ensure_token_valid()

        url = f"{API_BASE_URL}{path}"
        resp = self.session.post(url, json=payload, timeout=timeout)

        if getattr(resp, "status_code", 200) == 401:
            _LOGGER.warning("SolarOfThings: received 401; forcing token refresh")
            self._force_refresh_or_relogin()
            resp = self.session.post(url, json=payload, timeout=timeout)

        resp.raise_for_status()
        data = resp.json()

        if self._is_token_error_payload(data):
            _LOGGER.warning("SolarOfThings: received token error (code=8) on POST; forcing token refresh")
            self._force_refresh_or_relogin()
            resp = self.session.post(url, json=payload, timeout=timeout)
            resp.raise_for_status()
            data = resp.json()
            if self._is_token_error_payload(data) and self._auth_mode == "password" and self._user_id and self._password:
                _LOGGER.warning("SolarOfThings: token still rejected after refresh; forcing full re-login")
                self.login()
                resp = self.session.post(url, json=payload, timeout=timeout)
                resp.raise_for_status()
                data = resp.json()

        return data

    def _get(self, path: str, params: dict[str, Any], *, timeout: int = 30) -> dict[str, Any]:
        """Perform a GET to a data endpoint, refreshing the token once on 401 or code=8.

        Mirrors _post's retry behaviour: on a second 401 the nested
        _ensure_token_valid raises TokenExpiredError, which the coordinator
        turns into a re-auth flow.
        """
        self._ensure_token_valid()

        url = f"{API_BASE_URL}{path}"
        resp = self.session.get(url, params=params, timeout=timeout)

        if getattr(resp, "status_code", 200) == 401:
            _LOGGER.warning("SolarOfThings: received 401 on GET; forcing token refresh")
            self._force_refresh_or_relogin()
            resp = self.session.get(url, params=params, timeout=timeout)

        resp.raise_for_status()
        data = resp.json()

        if self._is_token_error_payload(data):
            _LOGGER.warning("SolarOfThings: received token error (code=8) on GET; forcing token refresh")
            self._force_refresh_or_relogin()
            resp = self.session.get(url, params=params, timeout=timeout)
            resp.raise_for_status()
            data = resp.json()
            if self._is_token_error_payload(data) and self._auth_mode == "password" and self._user_id and self._password:
                _LOGGER.warning("SolarOfThings: token still rejected after refresh; forcing full re-login")
                self.login()
                resp = self.session.get(url, params=params, timeout=timeout)
                resp.raise_for_status()
                data = resp.json()

        return data

    # ─── Public properties (for persistence in HA config entry) ───────────────

    @property
    def access_token(self) -> str:
        return self._access_token

    @property
    def refresh_token(self) -> str:
        return self._refresh_token

    @property
    def access_token_expires_iso(self) -> str:
        return self._access_expires.isoformat() if self._access_expires else ""

    @property
    def refresh_token_expires_iso(self) -> str:
        return self._refresh_expires.isoformat() if self._refresh_expires else ""

    # ─── Time helpers ──────────────────────────────────────────────────────────

    def _now(self) -> datetime:
        if ZoneInfo:
            try:
                return datetime.now(tz=ZoneInfo(self._time_zone))
            except Exception:
                return datetime.now()
        return datetime.now()

    def _format_time(self, dt: datetime) -> str:
        if ZoneInfo:
            try:
                dt = dt.astimezone(ZoneInfo(self._time_zone))
            except Exception:
                pass
        return dt.replace(microsecond=0).isoformat()

    # ─── Station → device listing ──────────────────────────────────────────────

    def list_devices(self, station_id: str, page_size: int = 50) -> list[dict[str, Any]]:
        """Return all devices under a station (paginated)."""
        devices: list[dict[str, Any]] = []
        page = 1
        total: int | None = None

        while True:
            data = self._post(
                API_DEVICE_LIST,
                {"page": page, "count": page_size, "stationId": station_id},
            )

            if data.get("code") not in (0, None):
                raise RuntimeError(
                    f"Device list error code={data.get('code')} "
                    f"message={data.get('message')}"
                )

            d = data.get("data") or {}
            total = d.get("total", total)
            batch = d.get("list") or []
            if not isinstance(batch, list):
                batch = []

            devices.extend(batch)

            if total is None:
                if len(batch) < page_size:
                    break
            else:
                if len(devices) >= int(total):
                    break
            if not batch:
                break
            page += 1

        return devices


    # ─── Time-series (per device) ──────────────────────────────────────────────

    def last_sample_time(self, device_id: str) -> str | None:
        """Timestamp of the newest sample returned by the last fetch."""
        return self._sample_times.get(device_id)


    def fetch_rendered_keys(self, device_id: str) -> set[str]:
        """Keys the portal is willing to display for this device.

        ``attribute/group`` returns the whole protocol; the same call with
        ``category=1&renderIn=1`` returns only what the app shows on the device
        page.  That is the list the user sees, and therefore the list entities
        should follow — a field the portal never displays (pv2 on a single-MPPT
        unit, the DC rectification probe) must not become a sensor here."""
        response = self._get(
            API_ATTRIBUTE_GROUPS,
            {"deviceId": device_id, "category": 1, "renderIn": 1},
        )
        data = (response.get("data") or {}) if isinstance(response, dict) else {}
        groups = data.get("attributesGroups")
        if not isinstance(groups, list):
            return set()
        return {
            attribute["key"]
            for group in groups
            if isinstance(group, dict)
            for attribute in (group.get("attributes") or [])
            if isinstance(attribute, dict) and isinstance(attribute.get("key"), str)
        }


    def fetch_state_fields(self, device_id: str) -> dict[str, Any]:
        """Return the fields the device currently reports (state/latest).

        Used as a capability probe: the catalogue lists every attribute the
        *protocol* defines, which is a superset of what a given model wires up
        (a single-MPPT unit still lists pv2Voltage).  A field that never
        appears here is not reported by this device at all.
        """
        response = self._get(
            API_STATE_LATEST, {"deviceId": device_id, "dataSource": 1}
        )
        data = (response.get("data") or {}) if isinstance(response, dict) else {}
        fields = data.get("fields")
        return fields if isinstance(fields, dict) else {}


    def fetch_catalogue(self, device_id: str) -> dict[str, Any]:
        """Return the device attribute catalogue.

        This is the portal's own definition of what the device exposes: every
        attribute carries ``isStateAttribute`` / ``isConfigAttribute`` /
        ``isWritableConfigAttribute`` and, when relevant, its unit and enum
        values.  Returned raw; ``attributes.parse_catalogue`` turns it into
        entity specs.  Called once per device and cached by the caller.
        """
        return self._get(API_ATTRIBUTE_GROUPS, {"deviceId": device_id})


    def fetch_device_details(self, device_id: str) -> dict[str, Any]:
        """Identity of one device, as the portal's own device card shows it.

        The device list carries a name and nothing else; this call adds the
        serial, the manufacturer, the rated power and the protocol, which is
        what ``DeviceInfo`` should carry instead of an id we invent.
        """
        response = self._get(API_DEVICE_DETAILS, {"deviceId": device_id})
        data = (response.get("data") or {}) if isinstance(response, dict) else {}
        return data if isinstance(data, dict) else {}

    def fetch_latest_data(
        self, device_id: str, keys: list[str] | None = None, since: str | None = None
    ) -> dict[str, Any]:
        """Fetch the latest readings for a device (last 1 hour).

        The historical time-series endpoint is the primary source.  Several
        inverter / WiFi-dongle firmware families never populate it, which leaves
        every realtime entity "unknown" even though the portal shows live data
        (issue #7).  For those devices we fall back to the live energy-flow
        endpoint and translate its field names onto the canonical sensor keys.
        """
        self._flow_cache.pop(device_id, None)
        latest_values = self._fetch_time_series_values(device_id, keys, since)

        flow_fields: dict[str, Any] | None = None
        missing = missing_realtime_keys(latest_values)
        # The loud diagnostics below are for devices with NO realtime data at
        # all.  A working device that merely lacks one key (an off-grid unit
        # never reporting feed-in) now also reaches the fallback, and must
        # not get a WARNING every poll for it.
        partial = has_realtime_values(latest_values)
        diag_level = logging.DEBUG if partial else logging.WARNING
        if missing:
            # Any gap, not only "everything missing": some firmware fills the
            # battery keys but none of the power keys (#35, #37), and the old
            # all-or-nothing test never ran the fallback for those.
            _LOGGER.debug(
                "SolarOfThings device %s: time-series missing %s; "
                "trying energy-flow fallback",
                device_id,
                missing,
            )
            try:
                fields = self.fetch_energy_flow(device_id)
            except TokenExpiredError:
                # Must reach the coordinator so it can start the re-auth flow.
                raise
            except EnergyFlowRuleNotConfiguredError as err:
                self._no_energy_flow.add(device_id)
                # A portal-side setup gap, not something a field mapping can
                # fix — but "no sensors, no warnings" (issue #21) looked
                # identical to a bug, so this needs to be loud by default.
                _LOGGER.log(
                    diag_level,
                    "SolarOfThings device %s: no energy-flow rule is configured "
                    "for this device in the Siseli portal (%s). Realtime sensors "
                    "will stay unavailable until an energy-flow rule is set up "
                    "for it there, or its historical time-series endpoint starts "
                    "returning data instead.",
                    device_id,
                    err,
                )
            except Exception as err:
                _LOGGER.debug(
                    "SolarOfThings device %s: energy-flow fallback unavailable: %s",
                    device_id,
                    err,
                )
            else:
                flow_fields = fields
                mapped = map_energy_flow_fields(fields)
                if mapped:
                    _LOGGER.debug(
                        "SolarOfThings device %s: energy-flow fallback resolved %s",
                        device_id,
                        sorted(mapped),
                    )
                    # Only fill gaps — never clobber a time-series reading.
                    # A key the time-series returned as None is a gap too
                    # (#35): setdefault() would have kept the None.
                    for key, value in mapped.items():
                        if _coerce_number(latest_values.get(key)) is None:
                            latest_values[key] = value
                elif fields:
                    # Unknown firmware variant: surface the field names so they
                    # can be added to ENERGY_FLOW_RULES from a bug report.
                    _LOGGER.log(
                        diag_level,
                        "SolarOfThings device %s: energy-flow returned %d field(s) "
                        "but none matched a known mapping. Please open an issue "
                        "with these key names: %s",
                        device_id,
                        len(fields),
                        sorted(fields),
                    )

        # Dual-MPPT strings named pv*/pv2* (HPVINV04, #51).  Reads only the
        # energy-flow payload this poll already has (the fallback above, or the
        # AC-output unit lookup); a healthy single-string device must not pay an
        # extra request per poll for a split it cannot use.  Voltages only fill
        # gaps.  Powers replace the time-series values because the device's own
        # generationPower has confirmed pvPower is MPPT1, not the total.
        strings = split_pv_strings(
            flow_fields if flow_fields is not None else self._flow_cache.get(device_id)
        )
        for key in ("pvInputVoltage", "pv2InputVoltage"):
            if key in strings and _coerce_number(latest_values.get(key)) is None:
                latest_values[key] = strings[key]
        for key in ("pvInputPower", "pv1InputPower", "pv2InputPower"):
            if key in strings:
                latest_values[key] = strings[key]

        self._apply_derived_values(latest_values)

        # Last resort for attributes the device writes only when they change
        # (pvPower, batteryCapacity): the time series has no row for them in
        # most windows, but the live snapshot always carries the current value.
        if keys:
            missing = [key for key in keys if latest_values.get(key) is None]
            if missing:
                try:
                    snapshot = self.fetch_state_fields(device_id)
                except Exception as err:  # noqa: BLE001 — a gap fill must not fail a poll
                    _LOGGER.debug(
                        "SolarOfThings device %s: snapshot gap fill failed: %s",
                        device_id,
                        err,
                    )
                    snapshot = {}
                for key in missing:
                    field = snapshot.get(key)
                    if isinstance(field, dict) and field.get("value") is not None:
                        latest_values[key] = field["value"]

        return latest_values

    def _fetch_time_series_values(
        self,
        device_id: str,
        keys: list[str] | None = None,
        since: str | None = None,
    ) -> dict[str, Any]:
        """Return the latest value per key from the historical time-series API.

        ``since`` is the timestamp of the newest sample already processed.  It
        becomes ``fromTime``, so a five-minute poll asks for five minutes of
        data instead of an hour.  It is clamped to a day: a long outage must not
        turn one poll into a month of rows.
        """
        end_time = self._now()
        start_time = end_time - timedelta(hours=1)
        if since:
            parsed = _parse_sample_time(since)
            if parsed is not None:
                latest_allowed = end_time - timedelta(minutes=1)
                earliest_allowed = end_time - timedelta(days=1)
                start_time = min(max(parsed, earliest_allowed), latest_allowed)

        # Some inverter models (e.g. Siseli HPVINV02 / "Inverter Top One"
        # gather protocol) report these three metrics under different key
        # names than the vendor's documented API. Request both the
        # documented key and the known alternate, and prefer whichever the
        # device actually populates — keeps this working for devices that
        # use either naming instead of hardcoding one over the other.
        ALIAS_GROUPS = [
            ("pvInputPower", "pvPower"),
            ("acOutputActivePower", "outputActivePower"),
            ("batterySOC", "batteryCapacity"),
        ]

        default_keys = [
            "pvInputPower",
            "pvPower",
            "acOutputActivePower",
            "outputActivePower",
            "batteryDischargeCurrent",
            "batteryChargingCurrent",
            "batteryVoltage",
            "feedInPower",
            "batterySOC",
            "batteryCapacity",
            # Per-string PV and grid voltage (#9, #36). Confirmed on the
            # Victor 19.2 (#9) and in PR #29's time-series capture.
            "pv2InputPower",
            "pvInputVoltage",
            "pv2InputVoltage",
            "acInputVoltage",
        ]

        # Catalogue-driven callers pass the list of attributes their device
        # declares as readings; without one, the historical default applies.
        # (Assigning the defaults to `keys` would have clobbered the argument
        # before it was ever read.)
        keys = list(dict.fromkeys(keys or default_keys))

        request_body = {
            "deviceId": device_id,
            # Only the newest sample per key is used, and the series is sampled
            # every few minutes: 50 points cover several hours without asking
            # the API for 2000 rows per key on every poll.
            "count": 50,
            "page": 1,
            "fromTime": self._format_time(start_time),
            "toTime": self._format_time(end_time),
            "orderByTimeAsc": True,
            "keys": keys,
        }
        data = self._post(API_TIME_SERIES, request_body)

        if data.get("code") not in (0, None):
            raise RuntimeError(
                f"Timeseries error code={data.get('code')} "
                f"message={data.get('message')}"
            )

        payload_data = (data.get("data") or {}).get("payload") or {}
        fields = payload_data.get("fields") or {}

        # The payload carries one timestamp per column, shared by every field.
        stamps = payload_data.get("timeSeries") or []
        newest = stamps[-1] if stamps else None
        if isinstance(newest, str) and newest:
            self._sample_times[device_id] = newest

        latest_values: dict[str, Any] = {}
        for key, arr in fields.items():
            if not isinstance(arr, list) or not arr:
                continue
            # The series is sparse: the newest sample can be null while older
            # ones in the same window carry a value (#35 did the same for the
            # energy-flow gap fill).
            value = next((item for item in reversed(arr) if item is not None), None)
            latest_values[key] = value

        # Some inverter models (e.g. Siseli HPVINV02) report pvInputPower,
        # acOutputActivePower and batterySOC under an alternate key name
        # instead of the documented one. Prefer the canonical key when the
        # device populates it; fall back to the alternate otherwise.
        aliased_keys: set[str] = set()
        for canonical, alternate in ALIAS_GROUPS:
            if latest_values.get(canonical) is None and latest_values.get(alternate) is not None:
                latest_values[canonical] = latest_values[alternate]
                aliased_keys.add(canonical)
            latest_values.pop(alternate, None)

        # Dual-MPPT firmware (Victor 19.2, #9) reports pvInputPower as PV1
        # ONLY — the portal labels it "PV1 Input Power" — with the second
        # string in pv2InputPower, same unit. PV Input Power is the total, so
        # add PV2 in; keep PV1 as its own sensor. Skipped when PV came from
        # the pvPower alias, which is already a device total (HPVINV02).
        # Unit of the documented PV keys (#70): W on the Victor (#9) and the
        # devices this integration was built on, but kW on PowMr ECO / MEGA-ECO
        # (#24, #70).  The time-series values carry no unit, so the factor
        # comes from the device's own energy-flow tag for the same key; W is
        # kept when no tag is available (the historic behaviour).  Applied
        # before the PV1 + PV2 sum so both strings use the same unit.
        if "pvInputPower" not in aliased_keys and any(
            _coerce_number(latest_values.get(k)) is not None
            for k in ("pvInputPower", "pv2InputPower")
        ):
            pv_scale = self._pv_power_unit_scale(device_id)
            if pv_scale != 1.0:
                for k in ("pvInputPower", "pv2InputPower"):
                    number = _coerce_number(latest_values.get(k))
                    if number is not None:
                        latest_values[k] = number * pv_scale

        if "pvInputPower" not in aliased_keys:
            pv1 = _coerce_number(latest_values.get("pvInputPower"))
            if pv1 is not None:
                latest_values["pv1InputPower"] = pv1
                pv2 = _coerce_number(latest_values.get("pv2InputPower"))
                if pv2 is not None:
                    latest_values["pvInputPower"] = pv1 + pv2

        # Unit normalisation: acOutputActivePower → W.  The time-series
        # endpoint sends bare numbers with no unit tag, and the key is kW on
        # most firmware but already W on others (Datouboss JC-5052, #42), so
        # the factor comes from the device's tagged energy-flow payload; kW is
        # assumed only when that tag is unavailable (the historic behaviour).
        # pvInputPower under the documented key was scaled above from its own
        # energy-flow tag (#70); via the pvPower alias it is kW (confirmed on
        # HPVINV02) and is converted here.
        if "acOutputActivePower" in latest_values:
            converted = _coerce_number(latest_values["acOutputActivePower"])
            if converted is not None:
                latest_values["acOutputActivePower"] = (
                    converted * self._ac_output_unit_scale(device_id)
                )

        if "pvInputPower" in aliased_keys:
            converted = _coerce_number(latest_values["pvInputPower"])
            if converted is not None:
                latest_values["pvInputPower"] = converted * 1000.0

        return latest_values


    def _ac_output_unit_scale(self, device_id: str) -> float:
        """Return the factor that turns time-series acOutputActivePower into W.

        Looked up once per device from the energy-flow payload's ``unit`` tag
        for the same key ("W" on the JC-5052 in #42, "kW" on the Gospower in
        #41).  Without a usable tag the historic kW assumption is kept, so
        devices that were already correct are unaffected.  A transport error
        is not cached, so the lookup is retried on the next poll.
        """
        cached = self._ac_output_scale.get(device_id)
        if cached is not None:
            return cached
        try:
            self.fetch_energy_flow(device_id)
        except TokenExpiredError:
            raise
        except EnergyFlowRuleNotConfiguredError:
            self._ac_output_scale[device_id] = 1000.0
        except Exception as err:  # noqa: BLE001 - diagnostic only
            _LOGGER.debug(
                "SolarOfThings device %s: AC output unit lookup failed: %s",
                device_id,
                err,
            )
            return 1000.0
        return self._ac_output_scale.setdefault(device_id, 1000.0)

    def _pv_power_unit_scale(self, device_id: str) -> float:
        """Return the factor that turns time-series pvInputPower into W (#70).

        Same lookup as :meth:`_ac_output_unit_scale`, from the energy-flow
        ``unit`` tag of ``pvInputPower`` (or ``pv2InputPower``).  Defaults to
        1.0 (already W) without a usable tag, so devices that were already
        correct are unaffected.  A transport error is not cached.
        """
        cached = self._pv_power_scale.get(device_id)
        if cached is not None:
            return cached
        try:
            self.fetch_energy_flow(device_id)
        except TokenExpiredError:
            raise
        except EnergyFlowRuleNotConfiguredError:
            self._pv_power_scale[device_id] = 1.0
        except Exception as err:  # noqa: BLE001 - diagnostic only
            _LOGGER.debug(
                "SolarOfThings device %s: PV power unit lookup failed: %s",
                device_id,
                err,
            )
            return 1.0
        return self._pv_power_scale.setdefault(device_id, 1.0)

    def fetch_energy_flow(self, device_id: str) -> dict[str, Any]:
        """Return the live energy-flow ``fields`` mapping for a device.

        Fallback source for firmware that never populates the time-series
        endpoint (issue #7).  Returns an empty dict when the endpoint responds
        without field data, so "no data" and "unsupported" behave identically.
        """
        data = self._get(API_ENERGY_FLOW, {"deviceId": device_id, "dataSource": 1})

        code = data.get("code")
        if code not in (0, None, "0"):
            message = data.get("message") or data.get("msg")
            if code in (70132, "70132"):
                raise EnergyFlowRuleNotConfiguredError(
                    f"Energy-flow error code={code} message={message}"
                )
            raise RuntimeError(f"Energy-flow error code={code} message={message}")

        payload = data.get("data") or {}
        if not isinstance(payload, dict):
            return {}
        state = payload.get("deviceAttributeState") or {}
        fields = state.get("fields") if isinstance(state, dict) else None
        if not isinstance(fields, dict):
            # Tolerate the values being nested directly under data.fields.
            fields = payload.get("fields")
        if not isinstance(fields, dict):
            fields = {}
        # Remember this device's unit for acOutputActivePower (#42).  The
        # JC-5052 has no acOutputActivePower block at all: its time-series
        # value arrives via the outputActivePower alias, which energy-flow
        # tags "W" (as is loadActivePower, the same quantity).  Take the tag
        # from the first of these keys that carries one; acOutputActivePower
        # wins, so devices that tag it are unaffected.
        unit = None
        for unit_key in _AC_OUTPUT_UNIT_KEYS:
            raw = fields.get(unit_key)
            tag = raw.get("unit") if isinstance(raw, dict) else None
            if isinstance(tag, str) and tag.strip().lower() in _POWER_UNIT_SCALE:
                unit = tag
                break
        if isinstance(unit, str) and unit.strip().lower() in _POWER_UNIT_SCALE:
            scale = _POWER_UNIT_SCALE[unit.strip().lower()]
            if self._ac_output_scale.get(device_id) != scale:
                _LOGGER.debug(
                    "SolarOfThings device %s: acOutputActivePower unit is %s",
                    device_id,
                    unit,
                )
            self._ac_output_scale[device_id] = scale
        else:
            self._ac_output_scale.setdefault(device_id, 1000.0)
        # Same for the documented PV keys (#70): kW on PowMr ECO / MEGA-ECO.
        pv_scale = None
        for unit_key in ("pvInputPower", "pv2InputPower"):
            raw = fields.get(unit_key)
            tag = raw.get("unit") if isinstance(raw, dict) else None
            if isinstance(tag, str) and tag.strip().lower() in _POWER_UNIT_SCALE:
                pv_scale = _POWER_UNIT_SCALE[tag.strip().lower()]
                break
        if pv_scale is not None:
            if self._pv_power_scale.get(device_id) != pv_scale:
                _LOGGER.debug(
                    "SolarOfThings device %s: pvInputPower scale is %s",
                    device_id,
                    pv_scale,
                )
            self._pv_power_scale[device_id] = pv_scale
        else:
            self._pv_power_scale.setdefault(device_id, 1.0)
        merged = _flatten_flow_cards(payload, fields)
        self._flow_cache[device_id] = merged
        return merged

    @staticmethod
    def _apply_derived_values(latest_values: dict[str, Any]) -> None:
        """Compute values the API does not report directly.

        Gap-filling only: when a source such as the energy-flow fallback already
        supplied a real measurement, it is kept rather than overwritten with an
        estimate.  On the time-series path none of these keys are ever returned
        by the API, so every one of them is still derived exactly as before.
        """
        # Battery power is only estimated when ALL three inputs are real
        # readings.  Treating a missing current as 0 A published a confident
        # 0 W while the battery was charging at ~800 W (Datouboss JC-5052,
        # #42: discharge current 0, charging current never reported).  An
        # unknown sensor is honest; a fabricated 0 W poisons statistics.
        if latest_values.get("batteryPower") is None:
            voltage = _coerce_number(latest_values.get("batteryVoltage"))
            discharge = _coerce_number(latest_values.get("batteryDischargeCurrent"))
            charge = _coerce_number(latest_values.get("batteryChargingCurrent"))
            if None not in (voltage, discharge, charge):
                latest_values["batteryPower"] = (discharge - charge) * voltage
            else:
                latest_values["batteryPower"] = None

        ac_output = _coerce_number(latest_values.get("acOutputActivePower")) or 0.0

        if latest_values.get("loadPower") is None:
            latest_values["loadPower"] = ac_output

        # Same rule for the grid-import estimate: it balances AC output
        # against PV and battery, so with battery power unknown the result
        # would be an invented number.  Devices that report a measured grid
        # value (mains power, or acInputPower — Gospower, #41) never reach
        # this estimate.
        if latest_values.get("gridPower") is None:
            battery_power = _coerce_number(latest_values.get("batteryPower"))
            if battery_power is None:
                latest_values["gridPower"] = None
            else:
                pv_power = _coerce_number(latest_values.get("pvInputPower")) or 0.0
                feed_in = _coerce_number(latest_values.get("feedInPower")) or 0.0
                latest_values["gridPower"] = max(
                    0.0, ac_output - pv_power + battery_power + feed_in
                )

    # ─── Monthly summary (station) ─────────────────────────────────────────────

    def fetch_monthly_summary(self, station_id: str) -> dict[str, Any]:
        """Fetch monthly PV summary for the current month."""
        now = self._now()
        year = now.year
        month_key = f"{year}-{str(now.month).zfill(2)}"

        data = self._post(
            f"{API_MONTHLY_SUMMARY}"
            f"?stationId={station_id}&summaryCategoryKey=pvInverterElectricityQuantityClass",
            {"time": str(year)},
            timeout=30,
        )

        if data.get("code") not in (0, None):
            raise RuntimeError(
                f"Monthly summary error code={data.get('code')} "
                f"message={data.get('message')}"
            )

        result = parse_monthly_summary(data, month_key)
        if _LOGGER.isEnabledFor(logging.DEBUG):
            _LOGGER.debug(
                "SolarOfThings station %s: monthly summary properties %s",
                station_id,
                _describe_summary_properties(data, month_key),
            )
        _LOGGER.debug(
            "SolarOfThings station %s: monthly summary %s -> %s",
            station_id,
            month_key,
            result,
        )

        # Keys confirmed on the owner's Sumry stations (2026-10-15 capture),
        # all kWh.  Anything missing reads UNKNOWN, never 0: a fabricated
        # 0 kWh is written into long-term statistics and cannot be removed.
        def _first(*keys: str) -> float | None:
            for key in keys:
                number = _coerce_number(result.get(key))
                if number is not None:
                    return number
            return None

        monthly: dict[str, Any] = {
            "monthly_pv_generated": _first("pvGeneratedEnergy"),
            "monthly_grid_import": _first("buyElectricityQuantity"),
            "monthly_total_consumption": _first(*MONTHLY_CONSUMPTION_KEYS),
        }
        pv = monthly["monthly_pv_generated"]
        load = monthly["monthly_total_consumption"]
        monthly["monthly_solar_percentage"] = (
            round(100.0 * pv / load, 1) if pv is not None and load else None
        )
        # This year's PV comes from the same yearly response: sum of its
        # real monthly points (#45).
        monthly["yearly_pv_generated"] = sum_real_points(data, "pvGeneratedEnergy")
        monthly.update(self._fetch_period_pv(station_id, now))
        return monthly

    def _summary(self, path: str, station_id: str, body: dict[str, Any] | None) -> Any:
        """POST one station summary endpoint; raise on a portal error code."""
        data = self._post(
            f"{path}?stationId={station_id}&summaryCategoryKey={SUMMARY_CATEGORY}",
            body or {},
            timeout=30,
        )
        if data.get("code") not in (0, None):
            raise RuntimeError(
                f"Summary error code={data.get('code')} message={data.get('message')}"
            )
        return data

    def _fetch_period_pv(self, station_id: str, now: datetime) -> dict[str, Any]:
        """Today's and lifetime PV energy for a station (#45).

        Today = this day's point in the month summary; lifetime = sum of the
        real yearly points in the total summary.  Each read is independent:
        a failure leaves that sensor unknown and never breaks the monthly ones.
        """
        out: dict[str, Any] = {"daily_pv_generated": None, "lifetime_pv_generated": None}
        day_key = now.strftime("%Y-%m-%d")
        try:
            data = self._summary(API_SUMMARY_MONTHLY, station_id, {"time": now.strftime("%Y-%m")})
            if _LOGGER.isEnabledFor(logging.DEBUG):
                _LOGGER.debug(
                    "SolarOfThings station %s: daily summary properties %s",
                    station_id, _describe_summary_properties(data, day_key),
                )
            out["daily_pv_generated"] = _coerce_number(
                parse_monthly_summary(data, day_key).get("pvGeneratedEnergy")
            )
        except TokenExpiredError:
            raise
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("SolarOfThings station %s: daily summary failed: %s", station_id, err)
        try:
            data = self._summary(API_SUMMARY_TOTAL, station_id, None)
            if _LOGGER.isEnabledFor(logging.DEBUG):
                _LOGGER.debug(
                    "SolarOfThings station %s: total summary properties %s",
                    station_id, _describe_summary_properties(data, str(now.year)),
                )
            out["lifetime_pv_generated"] = sum_real_points(data, "pvGeneratedEnergy")
        except TokenExpiredError:
            raise
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("SolarOfThings station %s: total summary failed: %s", station_id, err)
        return out

    # ─── Device settings ───────────────────────────────────────────────────────
    # The remote config endpoints require only a plain IOT-Token header (which the
    # session already carries) and pass deviceId as a URL query parameter rather
    # than in the JSON body.

    def _write_setting(self, device_id: str, key: str, value: Any) -> None:
        """Write a single device setting key=value via the remote config write API."""
        payload = {"deviceId": device_id, "key": key, "value": value}
        data = self._post(f"{API_SETTINGS_SET}?deviceId={device_id}", payload, timeout=30)
        if data.get("code") not in (0, None):
            raise RuntimeError(
                f"Settings write error code={data.get('code')} "
                f"message={data.get('message')} (key={key})"
            )

    def get_device_settings(self, device_id: str) -> dict[str, Any]:
        """Fetch the cached device settings from the remote config API.

        Returns a flat dict of {settingKey: settingObject} where each value
        contains at least 'key', 'value', and 'valueDisplay' fields.
        The endpoint accepts a plain IOT-Token header (no IOT-Open-Sign).
        """
        data = self._post(f"{API_SETTINGS_GET}?deviceId={device_id}", {}, timeout=30)
        if data.get("code") not in (0, None):
            raise RuntimeError(
                f"Settings fetch error code={data.get('code')} "
                f"message={data.get('message')}"
            )
        return data.get("data") or {}

    # Alias used by the coordinator in __init__.py
    fetch_settings = get_device_settings

    def update_device_settings(self, device_id: str, settings: dict[str, Any]) -> None:
        """Write multiple settings (one API call per key)."""
        for key, value in settings.items():
            self._write_setting(device_id, key, value)

    # ─── Convenience control helpers (called by select.py / switch.py) ─────────
    # Key names are the real device attribute keys returned by get_device_settings.
    # Output Source Priority:   USO=0, SUB=1, SBU=2
    # Charger Source Priority:  CSO=0, SNU=1, OSO=2
    # batteryPowerLimitingSetting: 0=OFF, 1=ON  (GRID switch)
    # acInputRangeSetting:         0=Appliance, 1=UPS

    # Operating-mode select maps HA option strings to integer values
    _OUTPUT_MODE_MAP: dict[str, int] = {
        "Utility First (USO)": 0,
        "Solar First (SUB)": 1,
        "Solar+Battery First (SBU)": 2,
    }
    _OUTPUT_MODE_REVERSE: dict[int, str] = {v: k for k, v in _OUTPUT_MODE_MAP.items()}

    # Charger-priority select
    _CHARGER_PRIORITY_MAP: dict[str, int] = {
        "Solar + Utility (CSO)": 0,
        "Solar First (SNU)": 1,
        "Solar Only (OSO)": 2,
    }
    _CHARGER_PRIORITY_REVERSE: dict[int, str] = {v: k for k, v in _CHARGER_PRIORITY_MAP.items()}

    def _resolve_write_key(self, canonical: str, settings: dict[str, Any] | None) -> str:
        """Return the actual writable-config key name to send for `canonical`.

        Falls back to the canonical name itself when `settings` wasn't passed
        or resolves to nothing — this keeps every device that already worked
        before #18 sending exactly the same key it always has.
        """
        if settings is None:
            return canonical
        return resolve_setting_key(settings, canonical) or canonical

    def set_operating_mode(
        self, device_id: str, mode: str, settings: dict[str, Any] | None = None
    ) -> None:
        """Set Output Source Priority.  mode is one of _OUTPUT_MODE_MAP keys.

        `settings` is the coordinator's cached get_device_settings() result;
        pass it so a device whose firmware exposes this control under a
        different key name (e.g. FCHAO's `setOutputSourcePriority`, #18) gets
        the working key instead of the documented one.
        """
        value = self._OUTPUT_MODE_MAP.get(mode)
        if value is None:
            raise ValueError(f"Unknown operating mode: {mode!r}. "
                             f"Valid options: {list(self._OUTPUT_MODE_MAP)!r}")
        key = self._resolve_write_key("outputSourcePrioritySetting", settings)
        self._write_setting(device_id, key, value)

    def set_battery_priority(
        self, device_id: str, mode: str, settings: dict[str, Any] | None = None
    ) -> None:
        """Set Charger Source Priority.  mode is one of _CHARGER_PRIORITY_MAP keys."""
        value = self._CHARGER_PRIORITY_MAP.get(mode)
        if value is None:
            raise ValueError(f"Unknown battery priority: {mode!r}. "
                             f"Valid options: {list(self._CHARGER_PRIORITY_MAP)!r}")
        key = self._resolve_write_key("chargerSourcePrioritySetting", settings)
        self._write_setting(device_id, key, value)

    def set_grid_charging(
        self, device_id: str, enabled: bool, settings: dict[str, Any] | None = None
    ) -> None:
        """Set AC Input Range: Appliance (0, grid charging allowed) / UPS (1, bypass)."""
        key = self._resolve_write_key("acInputRangeSetting", settings)
        self._write_setting(device_id, key, 0 if enabled else 1)

    def set_grid_feed_in(
        self, device_id: str, enabled: bool, settings: dict[str, Any] | None = None
    ) -> None:
        """Enable or disable the GRID grid switch (batteryPowerLimitingSetting)."""
        key = self._resolve_write_key("batteryPowerLimitingSetting", settings)
        self._write_setting(device_id, key, 1 if enabled else 0)

    def set_backup_mode(
        self, device_id: str, enabled: bool, settings: dict[str, Any] | None = None
    ) -> None:
        """Set Output Source Priority to SBU (backup/off-grid priority) when True,
        or SUB (solar-first, grid-supplemented) when False."""
        value = 2 if enabled else 1   # SBU=2 (battery before grid), SUB=1
        key = self._resolve_write_key("outputSourcePrioritySetting", settings)
        self._write_setting(device_id, key, value)

    def set_battery_charge_limit(
        self, device_id: str, percent: int, settings: dict[str, Any] | None = None
    ) -> None:
        """Set battery charge limit (0–100 %)."""
        key = self._resolve_write_key("batteryChargeLimit", settings)
        self._write_setting(device_id, key, percent)

    def set_max_charging_current(
        self, device_id: str, amps: int, settings: dict[str, Any] | None = None
    ) -> None:
        """Set the total charging current limit in amps."""
        key = self._resolve_write_key("maximumChargingCurrentSetting", settings)
        self._write_setting(device_id, key, int(amps))

    def set_max_mains_charging_current(
        self, device_id: str, amps: int, settings: dict[str, Any] | None = None
    ) -> None:
        """Set the charging current limit drawn from the mains, in amps."""
        key = self._resolve_write_key("maximumMainsChargingCurrentSetting", settings)
        self._write_setting(device_id, key, int(amps))

    def set_charging_window(
        self, device_id: str, window: str, settings: dict[str, Any] | None = None
    ) -> None:
        """Set the AC charging window as "HH:MM~HH:MM" ("00:00~00:00" disables it)."""
        key = self._resolve_write_key("acChargingTime", settings)
        self._write_setting(device_id, key, window)

    def set_grid_feeding_window(
        self, device_id: str, window: str, settings: dict[str, Any] | None = None
    ) -> None:
        """Set the grid feed-in window as "HH:MM~HH:MM"."""
        key = self._resolve_write_key("batteryEnergyGridFeedingTime", settings)
        self._write_setting(device_id, key, window)

    def set_battery_discharge_limit(
        self, device_id: str, percent: int, settings: dict[str, Any] | None = None
    ) -> None:
        """Set battery discharge limit / minimum SOC (0–100 %)."""
        key = self._resolve_write_key("batteryDischargeLimit", settings)
        self._write_setting(device_id, key, percent)

    def set_grid_charge_limit(
        self, device_id: str, watts: int, settings: dict[str, Any] | None = None
    ) -> None:
        """Set maximum grid charge power (0–5000 W)."""
        key = self._resolve_write_key("gridChargeLimit", settings)
        self._write_setting(device_id, key, watts)

    def set_max_total_charge_current(
        self, device_id: str, amps: int, settings: dict[str, Any] | None = None
    ) -> None:
        """Set the maximum total battery charge current (A)."""
        key = self._resolve_write_key("maxTotalChargeCurrentSetting", settings)
        self._write_setting(device_id, key, amps)

    def list_stations(self) -> list[dict[str, str]]:
        """Return the account's stations as [{"id": ..., "name": ...}].

        ``POST /apis/station/list`` is what the portal's own JS calls after
        login; found and verified by the #42 reporter.  Lets the config flow
        offer a dropdown instead of making users dig the Station ID out of
        DevTools — the step most of them get wrong (#14, #42: a DTU-ID or
        serial number entered instead).
        """
        data = self._post(API_STATION_LIST, {"page": 1, "count": 50})
        if data.get("code") not in (0, None, "0"):
            raise RuntimeError(
                f"Station list error code={data.get('code')} "
                f"message={data.get('message')}"
            )
        payload = data.get("data") or {}
        items = payload.get("list") if isinstance(payload, dict) else payload
        stations: list[dict[str, str]] = []
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict) or item.get("id") in (None, ""):
                continue
            station_id = str(item["id"])
            stations.append({"id": station_id, "name": str(item.get("name") or station_id)})
        return stations

    def test_connection(self, station_id: str) -> bool:
        """Return True if we can reach the device-list endpoint successfully."""
        try:
            devices = self.list_devices(station_id, page_size=1)
            return True
        except Exception as err:
            _LOGGER.error("SolarOfThings: connection test failed: %s", err)
            return False
