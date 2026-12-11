import re


MIN_LENGTH_REGEX = re.compile(r"^.{8,}$")
UPPERCASE_REGEX = re.compile(r"[A-Z]")
LOWERCASE_REGEX = re.compile(r"[a-z]")
DIGIT_REGEX = re.compile(r"\d")
SPECIAL_CHAR_REGEX = re.compile(r"[!@#$%^&*()\-_=+\[\]{}|;:'\",.<>?/~`]")


def validate_strong_password(password: str) -> str | None:
    if not MIN_LENGTH_REGEX.search(password):
        return "Password must be at least 8 characters long."
    if not UPPERCASE_REGEX.search(password):
        return "Password must contain at least one uppercase letter."
    if not LOWERCASE_REGEX.search(password):
        return "Password must contain at least one lowercase letter."
    if not DIGIT_REGEX.search(password):
        return "Password must contain at least one number."
    if not SPECIAL_CHAR_REGEX.search(password):
        return "Password must contain at least one special character (e.g., !@#$%^&*)."
    return None
