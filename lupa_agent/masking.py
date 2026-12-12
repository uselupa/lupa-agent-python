"""Keeps secrets out of captured output.

A value is replaced by ``***`` when the variable, attribute or key holding it has a sensitive name,
and text is scrubbed of anything shaped like a payment card number, a JSON web token, a bearer
credential, an e-mail address or a phone number, whatever the variable is called. The rules are the
same as in the Java agent, so that both hide the same things.
"""
import re

MASK = "***"

_FRAGMENTS = ("password", "passwd", "passphrase", "pwd", "secret", "token", "apikey", "authorization",
              "credential", "privatekey", "cardnumber", "cvv", "cvc", "ssn", "cookie", "sessionid", "sessionkey")
_WHOLE_NAMES = frozenset(("pin", "pan", "auth", "otp"))
_START_NAMES = _FRAGMENTS + tuple(_WHOLE_NAMES)
_names = list(_START_NAMES)   # what the server's Settings page says is hidden; starts as the built-in list
_rules_version = 0
_shapes = {"email": True, "phone": True, "card": True, "iban": True, "token": True, "urlLogin": True}
_extra_names = set()   # each entry: words joined by a space
_shown_names = set()   # empty: show everything that is not masked
_personal = True

_WORD_BREAK = re.compile(r"[_\-$\s]+|(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_CARD = re.compile(r"(?<![\d.])\d(?:[ -]?\d){14,18}(?![\d.])")
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
_PHONE_IN_TEXT = re.compile(r"\+\d(?:[ ()-]{0,2}\d){7,14}")
_PHONE_ALONE = re.compile(r"\+?\(?\d(?:[ ()-]{0,2}\d){8,14}")
_URL_LOGIN = re.compile(r"(?<=://)[^/\s:@]+:[^@\s/]+(?=@)")   # the name and password inside scheme://name:password@host
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}")


def _words(name):
    """'clientPhone', 'client_phone' and 'ClientPHONE' all become 'client phone'."""
    return " ".join(word.lower() for word in _WORD_BREAK.split(name.strip()) if word)


def add_names(names):
    for name in names:
        words = _words(name)
        if words:
            _extra_names.add(words)


def show_only(names):
    """Once any name is given, a value is shown only if its name contains one of them as a word."""
    for name in names:
        words = _words(name)
        if words:
            _shown_names.add(words)


def scrub_personal(on):
    global _personal
    _personal = bool(on)


def rules_version():
    """Which version of the server's rules this agent holds; 0 for the built-in rules."""
    return _rules_version


def apply(config):
    """Takes the rules saved on the server's Settings page. An unreadable setting changes nothing."""
    global _names, _rules_version, _shapes
    try:
        names = [_norm(str(item)) for item in config.get("names") or ()]
        shown = [_words(str(item)) for item in config.get("showOnly") or ()]
        shapes = config.get("shapes") or {}
        _shapes = {key: shapes.get(key) is not False for key in _shapes}
        _names = [name for name in names if name]
        _shown_names.clear()
        _shown_names.update(word for word in shown if word)
        _rules_version = int(config.get("version") or 0)
    except Exception:
        pass   # keep the rules in force: a setting that cannot be read must not loosen anything


def reset():
    """Back to the built-in rules alone."""
    global _personal, _names, _rules_version, _shapes
    _extra_names.clear()
    _shown_names.clear()
    _personal = True
    _names = list(_START_NAMES)
    _rules_version = 0
    _shapes = {key: True for key in _shapes}


def _norm(name):
    return name.lower().replace("_", "").replace("-", "").replace("$", "").replace(" ", "").strip()


def sensitive(name):
    normalized = _norm(name)
    words = None
    for entry in _names:
        if len(entry) >= 5:
            if entry in normalized:
                return True
        else:
            # a short name such as "pin" must be the whole name or a whole word: "shipping" is not "pin"
            if words is None:
                words = " " + _words(name) + " "
            if normalized == entry or " " + entry + " " in words:
                return True
    if _extra_names:
        words = " " + _words(name) + " "
        if any(" " + extra + " " in words for extra in _extra_names):
            return True
    return False


def hidden(name):
    """True if a value with this name must not be shown."""
    if sensitive(name):
        return True
    if not _shown_names or name == "self":
        return False
    words = " " + _words(name) + " "
    return not any(" " + shown + " " in words for shown in _shown_names)


def _luhn(candidate):
    total, doubled = 0, False
    for char in reversed(candidate):
        if not char.isdigit():
            continue
        digit = ord(char) - 48
        if doubled:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
        doubled = not doubled
    return total % 10 == 0


def scrub(text):
    """Replaces card numbers, web tokens, credentials, e-mail addresses and phone numbers inside text."""
    if len(text) < 6:
        return text
    phone = _personal and _shapes["phone"]
    email = _personal and _shapes["email"]
    if phone and _PHONE_ALONE.fullmatch(text.strip()):
        return MASK
    result = text
    if _shapes["token"]:
        result = _JWT.sub(MASK, result)
    if _shapes["urlLogin"]:
        result = _URL_LOGIN.sub(MASK, result)
    if email:
        result = _EMAIL.sub(MASK, result)
    if phone:
        result = _PHONE_IN_TEXT.sub(MASK, result)
    if _shapes["token"]:
        result = _BEARER.sub(lambda match: match.group(1) + " " + MASK, result)
    if not _shapes["card"]:
        return result
    return _CARD.sub(lambda match: MASK if _luhn(match.group()) else match.group(), result)
