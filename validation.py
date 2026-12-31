"""Shared input validation for slash commands, modals, and domain entry points."""

from __future__ import annotations

MIN_SKILL_RATING = 0
MAX_SKILL_RATING = 999
MAX_MODIFIER_MAGNITUDE = 9999
MIN_ROLL = 1
MAX_ROLL = 100
_SAFE_INTEGER_MAX = 2**53 - 1


class ValidationError(ValueError):
    """Typed validation failure carrying user-friendly messages."""

    def __init__(self, *messages: str) -> None:
        self.messages: list[str] = [m for m in messages if m]
        super().__init__("; ".join(self.messages) or "Invalid input.")


def _is_int(value: object) -> bool:
    # bool is a subclass of int in Python, but True/False are never valid dice or skills.
    return isinstance(value, int) and not isinstance(value, bool)


def validate_skill_rating(value: int, label: str = "Skill rating") -> int:
    if not _is_int(value) or not MIN_SKILL_RATING <= value <= MAX_SKILL_RATING:
        raise ValidationError(
            f"{label} must be a non-negative whole number between {MIN_SKILL_RATING} and {MAX_SKILL_RATING}."
        )
    return value


def validate_modifier(value: int, label: str = "Modifier") -> int:
    if not _is_int(value) or abs(value) > MAX_MODIFIER_MAGNITUDE:
        raise ValidationError(
            f"{label} must be a whole number between {-MAX_MODIFIER_MAGNITUDE} and {MAX_MODIFIER_MAGNITUDE}, such as 10 or -10."
        )
    return value


def validate_roll(value: int | None, label: str = "Manual roll") -> int | None:
    if value is None:
        return None
    if not _is_int(value) or not MIN_ROLL <= value <= MAX_ROLL:
        raise ValidationError(
            f"{label} must be a whole number between {MIN_ROLL} and {MAX_ROLL} (or omitted for a random roll)."
        )
    return value


def parse_integer(value: str, label: str, *, default: int | None = None) -> int | None:
    """Parse an integer typed into a modal, rejecting Python-only spellings like 1_000."""
    stripped = value.strip()
    if not stripped:
        return default
    if not stripped.lstrip("+-").isdecimal():
        raise ValidationError(f"{label} must be a whole number, such as 65 or -10.")
    number = int(stripped)
    if abs(number) > _SAFE_INTEGER_MAX:
        raise ValidationError(f"{label} is too large. Please enter a smaller whole number.")
    return number


def parse_skill_rating(value: str, label: str = "Skill rating", *, allow_blank: bool = False) -> int | None:
    """Parse a skill rating field: non-negative whole number in 0..999 (or blank if allowed)."""
    stripped = value.strip()
    if not stripped:
        if allow_blank:
            return None
        raise ValidationError(
            f"{label} must be a non-negative whole number between {MIN_SKILL_RATING} and {MAX_SKILL_RATING}, such as 65."
        )
    if not stripped.lstrip("+").isdecimal():
        raise ValidationError(
            f"{label} must be a non-negative whole number between {MIN_SKILL_RATING} and {MAX_SKILL_RATING}, such as 65."
        )
    return validate_skill_rating(int(stripped), label)


def parse_modifier(value: str, label: str = "Modifier", *, default: int = 0) -> int:
    stripped = value.strip()
    if not stripped:
        return default
    if not stripped.lstrip("+-").isdecimal():
        raise ValidationError(f"{label} must be a whole number, such as 10 or -10.")
    number = int(stripped)
    if abs(number) > _SAFE_INTEGER_MAX:
        raise ValidationError(f"{label} is too large. Please enter a smaller whole number.")
    return validate_modifier(number, label)


def parse_roll(value: str, label: str = "Manual roll") -> int | None:
    number = parse_integer(value, label)
    if number is not None and not MIN_ROLL <= number <= MAX_ROLL:
        raise ValidationError(f"{label} must be between {MIN_ROLL} and {MAX_ROLL}, or blank for a random roll.")
    return number
