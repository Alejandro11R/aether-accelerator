"""
Aether Download Accelerator - Download Schedule Configuration
Gestiona ventanas horarias diarias (incluyendo ventanas nocturnas que cruzan medianoche).
"""

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Optional

_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def validate_hhmm(value: Any, *, field_name: str = "hora") -> str:
    """Valida una cadena de hora en formato 24h HH:MM."""
    if not isinstance(value, str):
        raise ValueError(f"El campo '{field_name}' debe tener formato HH:MM")
    cleaned = value.strip()
    if not _HHMM_RE.fullmatch(cleaned):
        raise ValueError(f"El campo '{field_name}' debe tener formato HH:MM (00:00–23:59)")
    return cleaned


def _to_minutes(hhmm: str) -> int:
    hour_s, minute_s = hhmm.split(":", 1)
    return int(hour_s) * 60 + int(minute_s)


@dataclass
class ScheduleConfig:
    enabled: bool = False
    start_time: str = "23:00"
    stop_time: str = "07:00"

    def is_active_at(self, now: Optional[datetime] = None) -> bool:
        """Indica si el instante dado cae dentro de la ventana horaria configurada."""
        current = now or datetime.now()
        current_m = current.hour * 60 + current.minute
        start_m = _to_minutes(self.start_time)
        stop_m = _to_minutes(self.stop_time)
        if start_m == stop_m:
            return True
        if start_m < stop_m:
            return start_m <= current_m < stop_m
        # Ventana nocturna (cruza medianoche, p. ej. 23:00 -> 07:00)
        return current_m >= start_m or current_m < stop_m

    def to_dict(self) -> Dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "start_time": self.start_time,
            "stop_time": self.stop_time,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> "ScheduleConfig":
        if not isinstance(raw, dict):
            return cls()
        enabled = bool(raw.get("enabled", False))
        try:
            start_time = validate_hhmm(raw.get("start_time", "23:00"), field_name="start_time")
        except ValueError:
            start_time = "23:00"
        try:
            stop_time = validate_hhmm(raw.get("stop_time", "07:00"), field_name="stop_time")
        except ValueError:
            stop_time = "07:00"
        return cls(enabled=enabled, start_time=start_time, stop_time=stop_time)
