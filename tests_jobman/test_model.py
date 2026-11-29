from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError

from jobman.model import (
    EmploymentType,
    JobPosting,
    LanguageRequirement,
    Location,
    Organization,
    PayBasis,
    RemoteEligibility,
    Salary,
    SalaryPeriod,
    ValueOrigin,
)


def _posting(**overrides: object) -> JobPosting:
    data: dict[str, object] = {
        "source": "greenhouse",
        "namespace": "acme",
        "external_id": "1",
        "title": "Engineer (m/w/d)",
        "hiring_organization": {"name": "Acme"},
        "url": "https://boards.greenhouse.io/acme/jobs/1",
    }
    data.update(overrides)
    return JobPosting.model_validate(data)


def test_naive_datetime_is_rejected() -> None:
    with pytest.raises(ValidationError, match="timezone"):
        _posting(date_posted=datetime(2026, 1, 1, 12, 0))


def test_aware_datetime_is_converted_to_utc() -> None:
    vienna_winter = timezone(timedelta(hours=1))
    posting = _posting(date_posted=datetime(2026, 1, 1, 12, 0, tzinfo=vienna_winter))
    assert posting.date_posted == datetime(2026, 1, 1, 11, 0, tzinfo=UTC)
    assert posting.date_posted is not None
    assert posting.date_posted.utcoffset() == timedelta(0)


def test_iso_string_with_offset_is_converted_to_utc() -> None:
    posting = _posting(source_updated_at="2026-03-10T09:30:00-04:00")
    assert posting.source_updated_at == datetime(2026, 3, 10, 13, 30, tzinfo=UTC)


def test_models_are_frozen_and_forbid_extra_fields() -> None:
    posting = _posting()
    with pytest.raises(ValidationError):
        posting.title = "changed"  # type: ignore[misc]
    with pytest.raises(ValidationError, match="Extra inputs"):
        _posting(recruiter_email="someone@example.com")


@pytest.mark.parametrize("source", ["Greenhouse", "1abc", "a", "x" * 40, "has-dash"])
def test_source_id_pattern(source: str) -> None:
    with pytest.raises(ValidationError):
        _posting(source=source)


def test_title_and_external_id_must_not_be_empty() -> None:
    with pytest.raises(ValidationError):
        _posting(title="   ")
    with pytest.raises(ValidationError):
        _posting(external_id="")


def test_salary_requires_an_amount() -> None:
    with pytest.raises(ValidationError, match="min_amount or max_amount"):
        Salary(currency="EUR", period=SalaryPeriod.MONTH, origin=ValueOrigin.SOURCE)


def test_salary_rejects_min_above_max() -> None:
    with pytest.raises(ValidationError, match="min_amount > max_amount"):
        Salary(
            currency="EUR",
            min_amount=Decimal(5000),
            max_amount=Decimal(4000),
            period=SalaryPeriod.MONTH,
            origin=ValueOrigin.SOURCE,
        )


def test_austrian_salary_is_representable() -> None:
    salary = Salary(
        currency="EUR",
        min_amount=Decimal("3200"),
        period=SalaryPeriod.MONTH,
        basis=PayBasis.GROSS,
        payments_per_year=14,
        is_minimum=True,
        origin=ValueOrigin.PARSED,
        raw_text="ab EUR 3.200 brutto/Monat, Überzahlung möglich",
    )
    assert salary.payments_per_year == 14


@pytest.mark.parametrize("currency", ["€", "EURO", "ZZZ"])
def test_salary_currency_must_be_iso4217(currency: str) -> None:
    with pytest.raises(ValidationError):
        Salary(currency=currency, min_amount=Decimal(1), period=SalaryPeriod.YEAR, origin=ValueOrigin.SOURCE)


@pytest.mark.parametrize("country", ["XX", "AUT", "Austria"])
def test_location_country_must_be_iso3166_alpha2(country: str) -> None:
    with pytest.raises(ValidationError):
        Location(raw="Vienna", country=country)


def test_location_region_code_pattern() -> None:
    assert Location(raw="Wien", country="AT", region_code="AT-9").region_code == "AT-9"
    with pytest.raises(ValidationError):
        Location(raw="Wien", region_code="Wien")


@pytest.mark.parametrize("language", ["xx", "deu", "German"])
def test_language_must_be_iso639_1(language: str) -> None:
    with pytest.raises(ValidationError):
        LanguageRequirement(language=language)


def test_organization_name_required() -> None:
    with pytest.raises(ValidationError):
        Organization(name="")


def test_frozensets_serialize_sorted() -> None:
    posting = _posting(
        employment_types={EmploymentType.PART_TIME, EmploymentType.FULL_TIME, EmploymentType.INTERN},
        remote_eligibility=RemoteEligibility(countries=frozenset({"DE", "AT", "CH"})),
    )
    dumped = posting.model_dump(mode="json")
    assert dumped["employment_types"] == ["FULL_TIME", "INTERN", "PART_TIME"]
    assert dumped["remote_eligibility"]["countries"] == ["AT", "CH", "DE"]
