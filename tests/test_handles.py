import pytest

from services.handles import normalize, normalize_many

CASES = [
    ("+1 (555) 555-0101", "tel:+15555550101"),
    ("5555550101", "tel:+15555550101"),
    ("15555550101", "tel:+15555550101"),
    ("15555550101@s.whatsapp.net", "tel:+15555550101"),
    ("tel:+15555550101", "tel:+15555550101"),
    ("+44 20 7946 0958", "tel:+442079460958"),
    ("72345", "tel:72345"),
    ("123456789012@lid", "whatsapp:123456789012"),
    ("Dana@Example.com", "mailto:dana@example.com"),
    ("mailto:Dana@Example.com", "mailto:dana@example.com"),
    ("https://www.linkedin.com/in/Dana-Okafor/", "linkedin:dana-okafor"),
    ("linkedin:dana-okafor", "linkedin:dana-okafor"),
    ("me", "me"),
    ("whatsapp:123456789012", "whatsapp:123456789012"),
    ("tel:5555550101", "tel:+15555550101"),
    ("linkedin.com/in/dana-okafor", "linkedin:dana-okafor"),
    ("whatsapp:123456789012@lid", "whatsapp:123456789012"),
    ("whatsapp:15555550101@s.whatsapp.net", "tel:+15555550101"),
    ("linkedin:https://www.linkedin.com/in/Dana-Okafor/", "linkedin:dana-okafor"),
    ("linkedin:dana-okafor/", "linkedin:dana-okafor"),
    ("linkedin:/Dana-Okafor/", "linkedin:dana-okafor"),
    ("15555550101:12@s.whatsapp.net", "tel:+15555550101"),
    ("+15555550101@s.whatsapp.net", "tel:+15555550101"),
    ("123456789012:4@lid", "whatsapp:123456789012"),
    ("Dana Okafor <dana@example.com>", "mailto:dana@example.com"),
    ('"Dana Okafor" <Dana@Example.com>', "mailto:dana@example.com"),
    ("  'Dana Okafor'  < dana@example.com >  ", "mailto:dana@example.com"),
    ("<dana@example.com>", "mailto:dana@example.com"),
    ("mailto:Dana Okafor <dana@example.com>", "mailto:dana@example.com"),
]


@pytest.mark.parametrize("raw,expected", CASES)
def test_normalize(raw, expected):
    assert normalize(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "tel:",
        "mailto:",
        "linkedin:",
        "whatsapp:",
        "mailto:dana",
        "hello there",
        "dana okafor@example.com",
        "mailto:dana okafor@example.com",
        "Dana Okafor <dana okafor@example.com>",
        "Dana Okafor <>",
    ],
)
def test_bad_handle(raw):
    with pytest.raises(ValueError, match="bad handle") as excinfo:
        normalize(raw)
    assert raw.strip() == "" or raw not in str(excinfo.value)


def test_many_dedupes_in_order():
    assert normalize_many(["5555550101", "dana@example.com", "+15555550101"]) == [
        "tel:+15555550101",
        "mailto:dana@example.com",
    ]


def test_default_country_code_read_at_call_time(monkeypatch):
    monkeypatch.setenv("INBOX_DEFAULT_COUNTRY_CODE", "44")
    assert normalize("2079460958") == "tel:+442079460958"
