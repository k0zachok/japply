"""Enumerations of the canonical job model (ADR 0002)."""

from enum import StrEnum


class EmploymentType(StrEnum):
    """schema.org employmentType values."""

    FULL_TIME = "FULL_TIME"
    PART_TIME = "PART_TIME"
    CONTRACTOR = "CONTRACTOR"
    TEMPORARY = "TEMPORARY"
    INTERN = "INTERN"
    VOLUNTEER = "VOLUNTEER"
    PER_DIEM = "PER_DIEM"
    OTHER = "OTHER"


class ProgramType(StrEnum):
    """Extension: early-career programs common in DACH and elsewhere."""

    WORKING_STUDENT = "WORKING_STUDENT"
    THESIS = "THESIS"
    TRAINEE = "TRAINEE"
    APPRENTICESHIP = "APPRENTICESHIP"
    GRADUATE_PROGRAM = "GRADUATE_PROGRAM"


class Seniority(StrEnum):
    STUDENT = "STUDENT"
    ENTRY = "ENTRY"
    MID = "MID"
    SENIOR = "SENIOR"
    LEAD = "LEAD"
    EXECUTIVE = "EXECUTIVE"
    UNKNOWN = "UNKNOWN"


class RemotePolicy(StrEnum):
    ONSITE = "ONSITE"
    HYBRID = "HYBRID"
    REMOTE = "REMOTE"
    UNKNOWN = "UNKNOWN"


class GeoRegion(StrEnum):
    """Region words used by job boards; each expands to a country set."""

    WORLDWIDE = "WORLDWIDE"
    EUROPE = "EUROPE"
    EU = "EU"
    EEA = "EEA"
    DACH = "DACH"
    EMEA = "EMEA"
    AMERICAS = "AMERICAS"
    NORTH_AMERICA = "NORTH_AMERICA"
    LATAM = "LATAM"
    APAC = "APAC"


class SalaryPeriod(StrEnum):
    """schema.org unitText values."""

    HOUR = "HOUR"
    DAY = "DAY"
    WEEK = "WEEK"
    MONTH = "MONTH"
    YEAR = "YEAR"


class PayBasis(StrEnum):
    GROSS = "GROSS"
    NET = "NET"
    UNKNOWN = "UNKNOWN"


class ValueOrigin(StrEnum):
    """Provenance of derived values."""

    SOURCE = "SOURCE"
    PARSED = "PARSED"
    GEOCODED = "GEOCODED"


class CefrLevel(StrEnum):
    A1 = "A1"
    A2 = "A2"
    B1 = "B1"
    B2 = "B2"
    C1 = "C1"
    C2 = "C2"
    NATIVE = "NATIVE"


class PostingStatus(StrEnum):
    OPEN = "OPEN"
    MISSING = "MISSING"
    CLOSED = "CLOSED"


class CloseReason(StrEnum):
    ABSENT_FROM_SNAPSHOT = "ABSENT_FROM_SNAPSHOT"
    EXPIRED = "EXPIRED"
    TTL = "TTL"
    DETAIL_GONE = "DETAIL_GONE"
    BOARD_GONE = "BOARD_GONE"
