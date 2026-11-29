"""Canonical posting model aligned with schema.org JobPosting (ADR 0002)."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    field_serializer,
    model_validator,
)
from pydantic_extra_types.country import CountryAlpha2
from pydantic_extra_types.currency_code import ISO4217
from pydantic_extra_types.language_code import LanguageAlpha2

from jobman.model.enums import (
    CefrLevel,
    EmploymentType,
    GeoRegion,
    PayBasis,
    ProgramType,
    RemotePolicy,
    SalaryPeriod,
    Seniority,
    ValueOrigin,
)


def _to_utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


UtcDatetime = Annotated[AwareDatetime, AfterValidator(_to_utc)]
SourceId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)


class GeoPoint(_Frozen):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


class Location(_Frozen):
    """schema.org Place / PostalAddress."""

    raw: str = Field(max_length=500)
    country: CountryAlpha2 | None = None
    region_code: str | None = Field(default=None, pattern=r"^[A-Z]{2}-[A-Z0-9]{1,3}$")
    region_name: str | None = None
    city: str | None = None
    postal_code: str | None = None
    point: GeoPoint | None = None
    geonames_id: int | None = None
    origin: ValueOrigin = ValueOrigin.SOURCE
    confidence: float = Field(default=1.0, ge=0, le=1)


class RemoteEligibility(_Frozen):
    """schema.org applicantLocationRequirements."""

    countries: frozenset[CountryAlpha2] = frozenset()
    regions: frozenset[GeoRegion] = frozenset()
    timezones: frozenset[str] = frozenset()

    @field_serializer("countries", "regions", "timezones")
    def _sorted(self, value: frozenset[str]) -> list[str]:
        return sorted(value)


class Salary(_Frozen):
    """schema.org MonetaryAmount + QuantitativeValue."""

    currency: ISO4217
    min_amount: Decimal | None = Field(default=None, ge=0)
    max_amount: Decimal | None = Field(default=None, ge=0)
    period: SalaryPeriod
    basis: PayBasis = PayBasis.UNKNOWN
    payments_per_year: int | None = Field(default=None, ge=1, le=16)
    is_minimum: bool = False
    origin: ValueOrigin
    raw_text: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _check_range(self) -> "Salary":
        if self.min_amount is None and self.max_amount is None:
            raise ValueError("salary needs min_amount or max_amount")
        if self.min_amount is not None and self.max_amount is not None and self.min_amount > self.max_amount:
            raise ValueError("min_amount > max_amount")
        return self


class LanguageRequirement(_Frozen):
    language: LanguageAlpha2
    level: CefrLevel | None = None
    required: bool = True


class Organization(_Frozen):
    """schema.org hiringOrganization."""

    name: str = Field(min_length=1, max_length=300)
    website: HttpUrl | None = None


class JobPosting(_Frozen):
    """One record per source item; output of a connector's pure normalize()."""

    source: SourceId
    namespace: str = Field(default="", max_length=200)
    external_id: str = Field(min_length=1, max_length=200)

    title: str = Field(min_length=1, max_length=300)
    description_text: str = ""
    hiring_organization: Organization
    department: str | None = None
    url: HttpUrl
    apply_url: HttpUrl | None = None

    employment_types: frozenset[EmploymentType] = frozenset()
    program_types: frozenset[ProgramType] = frozenset()
    seniority: Seniority = Seniority.UNKNOWN

    locations: tuple[Location, ...] = ()
    remote_policy: RemotePolicy = RemotePolicy.UNKNOWN
    remote_eligibility: RemoteEligibility | None = None

    base_salary: Salary | None = None
    description_language: LanguageAlpha2 | None = None
    language_requirements: tuple[LanguageRequirement, ...] = ()

    date_posted: UtcDatetime | None = None
    source_updated_at: UtcDatetime | None = None
    valid_through: UtcDatetime | None = None

    @field_serializer("employment_types", "program_types")
    def _sorted(self, value: frozenset[str]) -> list[str]:
        return sorted(value)
