from __future__ import annotations

import json
import logging
import threading
from dataclasses import is_dataclass, replace
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

from .models import (
    AuditRecord,
    CommercialPackage,
    Company,
    CompanyEntitlement,
    DeliveryProfile,
    EntitlementScope,
    PageView,
    PasswordReset,
    RESET_MAIL_FAILED,
    RESET_NO_PASSWORD_YET,
    RESET_SENT,
    RESET_UNKNOWN,
    RESET_USED,
    RESET_USER_OFF,
    Recipient,
    SIGN_IN_BLOCKED,
    SIGN_IN_OK,
    SIGN_IN_REFUSED,
    SignIn,
    Subscription,
    TemporaryEntitlement,
    UserAccess,
    UserCredential,
    RuntimeAccess,
    PlatformAdminCredential,
    ALL_OF_THE_COMPANYS,
    merge_scope,
    scope_contains,
    scope_to_dict,
    switched_off,
)
from . import products
from .repository import PlatformAdminRepository
from .auth import (
    PLATFORM_ADMIN_EMAIL,
    hash_password,
    is_platform_admin_email,
    normalise_email,
    one_time_password,
    password_complaint,
    verify_password,
)

log = logging.getLogger(__name__)


def _application_address() -> str:
    """Where a customer signs in, for the footer of an alert. Never a reason to fail one."""
    try:
        from . import welcome

        return welcome.application_address()
    except Exception:  # noqa: BLE001
        return ""


def _in_utc(when: datetime) -> datetime:
    """The same moment, in UTC. A naive one is taken to be UTC already, as `_now` is.

    Attaching a timezone is not the same as converting to one, and the difference reached the
    store: a caller handing over 22:00 Bangkok had a tz-aware value, so the old check left it
    alone, and SQLite then kept "22:00" with nothing to say which 22:00 it was.
    """
    if when.tzinfo is None:
        return when.replace(tzinfo=timezone.utc)
    return when.astimezone(timezone.utc)

# Whose day a day is. Every timestamp in the store is UTC, which is right for joining them and
# wrong for counting them: at seven in the morning in Bangkok, UTC is still on yesterday, so
# "sign-ins today" read off the UTC date would show an empty morning every morning. The delivery
# schedule already defaults to this zone. Defined here rather than in `ui`, because the sign-in
# alerts need the same boundary and two copies of a day boundary is two answers to one question.
WORKING_DAY_ZONE = "Asia/Bangkok"


def working_day_zone() -> ZoneInfo:
    return ZoneInfo(WORKING_DAY_ZONE)


def working_day_began(now: datetime) -> datetime:
    """Midnight of the reader's own day, as a UTC instant the store can be asked about."""
    here = now.astimezone(working_day_zone())
    return here.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


# How long after a reader's last page they still count as here. Streamlit has no logout event to
# wait for - a customer closes the tab and nothing is sent - so "signed in now" can only ever mean
# "was reading a moment ago", and this is the length of that moment.
STILL_HERE = timedelta(minutes=15)


class PlatformAdminError(RuntimeError):
    pass


class EntitlementViolation(PlatformAdminError):
    pass


class RecipientDomainViolation(PlatformAdminError):
    pass


class SignInRefused(PlatformAdminError):
    """The email and password did not open an account.

    One exception with one message for every reason the pair failed - no such user, wrong
    password, no password handed out yet. A sign-in screen that says "no account with that
    address" tells a stranger which of our customers' addresses are real.
    """


class ConfigurationError(PlatformAdminError):
    pass


def said_to_the_customer(error: Exception) -> str | None:
    """The sentence for the person at the door, where the refusal carries one.

    A refusal is written twice since v1.2.139: once for us, which is `str(error)` and what the
    change history, the tests and Platform Admin read, and once for the customer who has just
    proved their password. Raj Ratnam's buyer signing in a day before Sheela Foam's product
    starts would have read "company has no entitlement and holds no product: SHEELA-FOAM".
    """
    return getattr(error, "for_the_customer", None)


def _day(value: date) -> str:
    return f"{value.day} {value:%B %Y}"


def _jsonable(value):
    if isinstance(value, EntitlementScope):
        return scope_to_dict(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (set, frozenset, tuple, list)):
        return sorted(_jsonable(v) for v in value)
    if is_dataclass(value):
        return {name: _jsonable(getattr(value, name)) for name in value.__dataclass_fields__}
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in sorted(value.items(), key=lambda item: str(item[0]))}
    return value


def _json(value) -> str:
    if value is None:
        return "{}"
    return json.dumps(_jsonable(value), sort_keys=True, separators=(",", ":"))


def _dimension_allows(allowed: frozenset[str], requested: frozenset[str]) -> bool:
    return not requested or "*" in allowed or requested.issubset(allowed)


class PlatformAdminService:
    def __init__(self, repo: PlatformAdminRepository, now_fn=None, *, alerts_inline: bool = False):
        self.repo = repo
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        # Sign-in alerts go on a thread so a customer never waits for somebody else's email. A
        # test asserting on what was sent would then be racing that thread, so it asks for the
        # sending to happen on its own thread instead. Nothing in the application sets this.
        self._alerts_inline = bool(alerts_inline)

    def _now(self) -> datetime:
        value = self._now_fn()
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def _who_and_why(self, actor: str, reason: str) -> None:
        """Asked for BEFORE anything is written. Every write that is recorded starts here.

        Each of these used to write the record and then write the change history, and it is the
        change history that insists on a name and a reason. So a save without a reason was refused
        on the screen and had already happened in the store - the one kind of change this module
        exists to prevent, an unrecorded one (found 24 November 2026).
        """
        if not str(actor or "").strip():
            raise ConfigurationError("Fill in 'Changed by' before saving. Nothing was changed.")
        if not str(reason or "").strip():
            raise ConfigurationError("Give a change reason before saving. Nothing was changed.")

    def _audit(self, *, company_id: str, entity_type: str, entity_id: str, action: str,
               actor: str, old_value, new_value, reason: str, effective_date: date | None = None) -> AuditRecord:
        if not actor.strip():
            raise ConfigurationError("actor is required for audited changes")
        if not reason.strip():
            raise ConfigurationError("reason is required for audited changes")
        now = self._now()
        record = AuditRecord(
            audit_id=str(uuid4()), company_id=company_id, entity_type=entity_type,
            entity_id=entity_id, action=action, actor=actor.strip(),
            old_value_json=_json(old_value), new_value_json=_json(new_value),
            reason=reason.strip(), effective_date=effective_date or now.date(), changed_at=now,
        )
        self.repo.append_audit(record)
        return record

    def platform_admin_password_is_set(self) -> bool:
        return self.repo.get_platform_admin_credential() is not None

    def set_initial_platform_admin_password(self, email: str, password: str) -> None:
        if not is_platform_admin_email(email):
            raise ConfigurationError("only Stefan Hermes may initialize Platform Admin access")
        if self.repo.get_platform_admin_credential() is not None:
            raise ConfigurationError("the Platform Admin password has already been set")
        if not password:
            raise ConfigurationError("password cannot be empty")
        digest = hash_password(password)
        credential = PlatformAdminCredential(
            email=PLATFORM_ADMIN_EMAIL,
            password_hash=digest.password_hash,
            password_salt=digest.password_salt,
            password_iterations=digest.password_iterations,
            password_set_at=self._now(),
        )
        self.repo.set_platform_admin_credential(credential)
        self._audit(
            company_id="__platform__",
            entity_type="platform_admin_auth",
            entity_id=PLATFORM_ADMIN_EMAIL,
            action="INITIAL_PASSWORD_SET",
            actor=PLATFORM_ADMIN_EMAIL,
            old_value=None,
            new_value={"email": PLATFORM_ADMIN_EMAIL, "password_set": True},
            reason="Initial Platform Admin password set",
        )

    def change_platform_admin_password(self, email: str, current_password: str,
                                       new_password: str) -> None:
        """The Platform Admin replacing their own password. Proving the old one is part of it.

        Stefan, 27 November 2026: *"How do I change my Platform Admin PW?"* He could not. The
        password could be set once, on the first visit, and never again; the only way to another
        one was to remove the record from the store by hand - which reopens "first login: set
        the Platform Admin password" to whoever arrives next and types his address.

        Held to the rules a customer's password is held to (`password_complaint`). The first one
        never was: any text that was not empty was taken.
        """
        if not self.verify_platform_admin_password(email, current_password):
            raise SignInRefused("that is not the current Platform Admin password")
        if new_password == current_password:
            raise ConfigurationError("the new password has to be a different one")
        complaint = password_complaint(new_password)
        if complaint:
            raise ConfigurationError(complaint)
        digest = hash_password(new_password)
        self.repo.set_platform_admin_credential(PlatformAdminCredential(
            email=PLATFORM_ADMIN_EMAIL,
            password_hash=digest.password_hash,
            password_salt=digest.password_salt,
            password_iterations=digest.password_iterations,
            password_set_at=self._now(),
        ))
        # That it was changed, by whom and when. Neither password, and nothing made from one.
        self._audit(
            company_id="__platform__",
            entity_type="platform_admin_auth",
            entity_id=PLATFORM_ADMIN_EMAIL,
            action="PASSWORD_CHANGED",
            actor=PLATFORM_ADMIN_EMAIL,
            old_value={"email": PLATFORM_ADMIN_EMAIL, "password_set": True},
            new_value={"email": PLATFORM_ADMIN_EMAIL, "password_set": True},
            reason="Platform Admin password changed by its holder",
        )

    def verify_platform_admin_password(self, email: str, password: str) -> bool:
        """The other door, and the one worth watching most (v2.1 records it).

        A wrong password here is somebody trying for the workspace that holds every customer's
        contract, so each attempt is written down with `detail` saying it was this door. Called
        only when the admin form is submitted, never on a rerun, so one row is one attempt.
        """
        if not is_platform_admin_email(email):
            self._record_sign_in(email=email, outcome=SIGN_IN_REFUSED, at=None,
                                 detail="platform admin door: not the admin address")
            return False
        credential = self.repo.get_platform_admin_credential()
        if credential is None or not is_platform_admin_email(credential.email):
            self._record_sign_in(email=email, outcome=SIGN_IN_REFUSED, at=None,
                                 detail="platform admin door: no admin password is set")
            return False
        opened = verify_password(
            password,
            password_hash=credential.password_hash,
            password_salt=credential.password_salt,
            password_iterations=credential.password_iterations,
        )
        self._record_sign_in(
            email=email, outcome=SIGN_IN_OK if opened else SIGN_IN_REFUSED, at=None,
            detail="platform admin door" if opened else "platform admin door: wrong password",
        )
        return opened

    def create_company(self, company: Company, *, actor: str, reason: str) -> Company:
        self._who_and_why(actor, reason)
        old = self.repo.get_company(company.company_id)
        self.repo.upsert_company(company)
        self._audit(
            company_id=company.company_id, entity_type="company", entity_id=company.company_id,
            action="UPDATE" if old else "CREATE", actor=actor, old_value=old,
            new_value=company, reason=reason,
        )
        return company

    def save_package(self, package: CommercialPackage, *, actor: str, reason: str) -> CommercialPackage:
        self._who_and_why(actor, reason)
        old = self.repo.get_package(package.package_id)
        self.repo.upsert_package(package)
        self._audit(
            company_id="HTC", entity_type="commercial_package", entity_id=package.package_id,
            action="UPDATE" if old else "CREATE", actor=actor, old_value=old,
            new_value=package, reason=reason,
        )
        return package

    def set_permanent_entitlement(self, entitlement: CompanyEntitlement, *, actor: str, reason: str) -> CompanyEntitlement:
        self._who_and_why(actor, reason)
        if not self.repo.get_company(entitlement.company_id):
            raise ConfigurationError(f"unknown company: {entitlement.company_id}")
        old = self.repo.get_company_entitlement(entitlement.company_id)
        self.repo.set_company_entitlement(entitlement)
        self._audit(
            company_id=entitlement.company_id, entity_type="company_entitlement",
            entity_id=entitlement.entitlement_id, action="UPDATE" if old else "SET",
            actor=actor, old_value=old, new_value=entitlement, reason=reason,
        )
        return entitlement

    def create_entitlement_from_package(self, *, company_id: str, package_id: str, entitlement_id: str,
                                        effective_from: datetime, actor: str, reason: str) -> CompanyEntitlement:
        self._who_and_why(actor, reason)
        package = self.repo.get_package(package_id)
        if package is None or not package.active:
            raise ConfigurationError(f"active package not found: {package_id}")
        entitlement = CompanyEntitlement(
            entitlement_id=entitlement_id, company_id=company_id, scope=package.scope,
            effective_from=effective_from, effective_to=None, package_id=package_id,
        )
        return self.set_permanent_entitlement(entitlement, actor=actor, reason=reason)

    def grant_temporary_entitlement(self, entitlement: TemporaryEntitlement, *, actor: str, reason: str) -> TemporaryEntitlement:
        self._who_and_why(actor, reason)
        if entitlement.effective_to <= entitlement.effective_from:
            raise ConfigurationError("temporary entitlement must expire after it starts")
        if not self.repo.get_company(entitlement.company_id):
            raise ConfigurationError(f"unknown company: {entitlement.company_id}")
        old = next((x for x in self.repo.list_temporary_entitlements(entitlement.company_id)
                    if x.entitlement_id == entitlement.entitlement_id), None)
        self.repo.upsert_temporary_entitlement(entitlement)
        self._audit(
            company_id=entitlement.company_id, entity_type="temporary_entitlement",
            entity_id=entitlement.entitlement_id, action="UPDATE" if old else "GRANT",
            actor=actor, old_value=old, new_value=entitlement, reason=reason,
        )
        return entitlement

    def save_subscription(self, subscription: Subscription, *, actor: str, reason: str) -> Subscription:
        """Record a product a customer holds. Refuses anything the price list does not price."""
        self._who_and_why(actor, reason)
        if not self.repo.get_company(subscription.company_id):
            raise ConfigurationError(f"unknown company: {subscription.company_id}")
        if not subscription.subscription_id.strip():
            raise ConfigurationError("a subscription needs an ID")
        if not subscription.regions:
            raise ConfigurationError("Choose at least one origin region. Nothing was changed.")
        try:
            products.price(subscription.product, subscription.edition,
                           subscription.material_group, len(subscription.regions),
                           discount=subscription.annual_discount)
            for code in subscription.regions:
                products.region(code)
        except ValueError as exc:
            raise ConfigurationError(f"{exc}. Nothing was changed.") from exc
        if subscription.effective_to is not None and subscription.effective_to <= subscription.effective_from:
            raise ConfigurationError("A subscription must end after it starts. Nothing was changed.")
        old = self.repo.get_subscription(subscription.subscription_id)
        if old is not None and old.company_id != subscription.company_id:
            raise ConfigurationError("that subscription ID belongs to another customer")
        self.repo.upsert_subscription(subscription)
        self._audit(
            company_id=subscription.company_id, entity_type="subscription",
            entity_id=subscription.subscription_id, action="UPDATE" if old else "CREATE",
            actor=actor, old_value=old, new_value=subscription, reason=reason,
        )
        return subscription

    def subscription_scope(self, subscription: Subscription) -> EntitlementScope:
        """What one product opens. Worked out, never stored: see `repository.subscriptions`."""
        return products.scope_for(subscription.product, subscription.edition,
                                  subscription.material_group, subscription.regions)

    def effective_company_scope(self, company_id: str, *, at: datetime | None = None,
                                contract_in_force: bool = True) -> EntitlementScope:
        """What a customer may see in the application at `at`.

        `contract_in_force=False` leaves out what the customer's CONTRACT gives - the contractual
        entitlement and the temporary grants - and keeps what their products give. A product runs
        on its own dates (v1.2.134): see `resolve_user_access`.

        Three sources, joined: the contractual entitlement, any temporary grant in force, and
        every Direct Access subscription in force (v1.2.133). The Price Monitor and Forecast
        Alerts are NOT joined in. They are sent to a customer; they open nothing in the
        application, and a customer who holds Direct Access for Flexible Foam and the Monitor for
        Rigid Foam has not bought Rigid Foam in the application (Stefan, 26 November 2026: the
        products are sold separately).

        One limit, stated because it is real: a scope is a list of chemicals and a list of
        geographies, not pairs. Two Direct Access subscriptions for different groups in different
        regions open each group in both regions. The Products page says so when it happens.
        """
        at = at or self._now()
        permanent = self.repo.get_company_entitlement(company_id)
        held = [one for one in self.repo.list_subscriptions(company_id) if one.is_active(at)]
        if permanent is None and not held:
            raise ConfigurationError(
                f"company has no entitlement and holds no product: {company_id}")
        result = EntitlementScope()
        if contract_in_force:
            if permanent is not None and permanent.is_active(at):
                result = permanent.scope
            for temporary in self.repo.list_temporary_entitlements(company_id):
                if temporary.is_active(at):
                    result = merge_scope(result, temporary.scope)
        for one in held:
            if one.product == products.DIRECT_ACCESS:
                result = merge_scope(result, self.subscription_scope(one))
        return result

    def scope_held_or_to_come(self, company_id: str, *, at: datetime | None = None) -> EntitlementScope:
        """What a user of this customer may be given: what it holds today and what has yet to start.

        v1.2.139. Sheela Foam accepted on 26 November 2026 for a product that starts later, and
        the account could not be prepared: `create_user` asked what the company holds TODAY, a
        product that has not started is not held today, and the answer was "company has no
        entitlement and holds no product". Stefan would have had to wait for the first morning
        of the subscription to make the users and hand out their passwords.

        Nothing is opened early by this. What a user sees is worked out at every sign-in from
        what is in force that day (`resolve_user_access`); this only decides what a user may be
        NAMED for. Direct Access products that have yet to start count, and so does a contractual
        entitlement that has yet to start, which is the same account prepared the other way.
        """
        at = at or self._now()
        to_come = [self.subscription_scope(one) for one in self.repo.list_subscriptions(company_id)
                   if one.product == products.DIRECT_ACCESS and one.effective_from > at
                   and (one.effective_to is None or one.effective_to > one.effective_from)]
        permanent = self.repo.get_company_entitlement(company_id)
        if (permanent is not None and permanent.effective_from > at
                and (permanent.effective_to is None
                     or permanent.effective_to > permanent.effective_from)):
            to_come.append(permanent.scope)
        try:
            result = self.effective_company_scope(company_id, at=at)
        except ConfigurationError:
            if not to_come:
                raise
            result = EntitlementScope()
        for scope in to_come:
            result = merge_scope(result, scope)
        return result

    def _access_windows(self, company: Company) -> list[tuple[date, date | None]]:
        """Every stretch in which this customer may open the application: (first day, end).

        The end is the day the page that set it calls its end - a product's "Ends on", a
        contract's last day - or None for one that runs on.
        """
        windows: list[tuple[date, date | None]] = []
        for one in self.repo.list_subscriptions(company.company_id):
            if one.product != products.DIRECT_ACCESS:
                continue
            if one.effective_to is not None and one.effective_to <= one.effective_from:
                continue                                  # deleted before it ever started
            windows.append((one.effective_from.date(),
                            one.effective_to.date() if one.effective_to else None))
        permanent = self.repo.get_company_entitlement(company.company_id)
        if permanent is not None and permanent.scope.application_access:
            first = max(permanent.effective_from.date(), company.contract_effective_from)
            ends = [end for end in (
                permanent.effective_to.date() if permanent.effective_to else None,
                company.contract_effective_to) if end is not None]
            last = min(ends) if ends else None
            if last is None or last >= first:
                windows.append((first, last))
        return windows

    def access_starts_on(self, company_id: str, *, at: datetime | None = None) -> date | None:
        """The day this customer's access begins, when it has not begun yet. Otherwise None."""
        company = self.repo.get_company(company_id)
        if company is None:
            return None
        at = at or self._now()
        try:
            if self.effective_company_scope(company_id, at=at).application_access:
                return None
        except ConfigurationError:
            pass
        to_come = [first for first, _last in self._access_windows(company) if first > at.date()]
        return min(to_come) if to_come else None

    def _words_when_nothing_opens(self, company: Company, at: datetime) -> str:
        """What to say to a customer whom the dates, or what was bought, keep out today."""
        today = at.date()
        windows = self._access_windows(company)
        to_come = [first for first, _last in windows if first > today]
        if to_come:
            return (f"Your access starts on {_day(min(to_come))}. "
                    "You can sign in from that day.")
        ended = [last for first, last in windows if last is not None and first <= today]
        if ended:
            return (f"Your access ended on {_day(max(ended))}. "
                    f"To continue, write to {PLATFORM_ADMIN_EMAIL}.")
        return ("Your subscription does not include access to this application. "
                f"Write to {PLATFORM_ADMIN_EMAIL}.")

    @staticmethod
    def _refused(ours: str, theirs: str) -> EntitlementViolation:
        refusal = EntitlementViolation(ours)
        refusal.for_the_customer = theirs
        return refusal


    def resolve_user_access(self, email: str, *, at: datetime | None = None) -> RuntimeAccess:
        user = self.repo.find_user_by_email(email)
        if user is None or not user.active:
            raise self._refused(
                "no active application user is configured for this identity",
                f"This account is switched off. Write to {PLATFORM_ADMIN_EMAIL}.")
        company = self.repo.get_company(user.company_id)
        if company is None or company.status not in {"ACTIVE", "TRIAL"}:
            raise self._refused(
                "the user's company is not active",
                "Access for your company is switched off at the moment. "
                f"Write to {PLATFORM_ADMIN_EMAIL}.")
        # The contract dates decide what the CONTRACT gives: the contractual entitlement and any
        # temporary grant. A product decides for itself, by its own start and end (v1.2.134).
        #
        # Until then the contract dates decided everything, and there is one pair of them per
        # customer. A customer whose trial contract ran out in February and who bought Direct
        # Access for a year in January would have been refused at the door in February, with a
        # paid product in force - and two products with different terms could not be told apart
        # at all (CR-2026-11-26-01, section 4.1; Stefan, 26 November 2026: sold separately).
        at = at or self._now()
        today = at.date()
        in_contract = not (today < company.contract_effective_from or (
            company.contract_effective_to is not None and today > company.contract_effective_to))
        try:
            parent = self.effective_company_scope(user.company_id, at=at,
                                                  contract_in_force=in_contract)
        except ConfigurationError as nothing_held:
            # Ours stays as it is - the same error, the same words. The customer's is added.
            nothing_held.for_the_customer = self._words_when_nothing_opens(company, at)
            raise
        if not in_contract and not parent.application_access:
            raise self._refused("the company's contract is not active",
                                self._words_when_nothing_opens(company, at))
        # A USER FOLLOWS THE SUBSCRIPTION. Stefan, 8 December 2026: *"a SF user needs to follow
        # the subscription, this choice with a * should not even be possible to make."*
        #
        # There were two levels here and the second one earned nothing. A user's own scope could
        # only narrow the company's, so the only question it ever answered was whether one named
        # person at a customer should see less than the customer bought - which nobody has ever
        # wanted, and which cost a form full of fields, a rule about what may be saved, and an
        # intersection at every sign-in that had to be explained before anyone could say what a
        # given person sees. What a user sees is what the company holds. One level.
        scope = parent
        if not scope.application_access:
            raise self._refused("application access is not included in the active entitlement",
                                self._words_when_nothing_opens(company, at))
        # One person at a customer is kept out by switching their account off, which is refused at
        # the top of this function in their own words. It was also possible to leave the account on
        # and take the application out of their scope, which said something different for the same
        # situation; there is one way now.
        return RuntimeAccess(company=company, user=user, scope=scope)

    # ----------------------------------------------------------------- signing a customer in

    def user_password_is_set(self, email: str) -> bool:
        return self.repo.get_user_credential(email) is not None

    def set_user_password(self, email: str, password: str, *, actor: str, reason: str,
                          must_change: bool = True) -> None:
        """Give an application user a password. Stefan hands out the first one; this writes it.

        `must_change` defaults to true because the first password travels - it is said on a call or
        written in a mail - and the account has to stop being guarded by it the moment the customer
        is in. The customer's own change calls this with false.
        """
        self._who_and_why(actor, reason)
        user = self.repo.find_user_by_email(email)
        if user is None:
            raise ConfigurationError(f"no application user is configured for {normalise_email(email)}")
        if not user.active:
            raise ConfigurationError("this application user is switched off")
        complaint = password_complaint(password)
        if complaint:
            raise ConfigurationError(complaint)
        digest = hash_password(password)
        existed = self.repo.get_user_credential(user.email) is not None
        self.repo.set_user_credential(UserCredential(
            email=normalise_email(user.email),
            user_id=user.user_id,
            password_hash=digest.password_hash,
            password_salt=digest.password_salt,
            password_iterations=digest.password_iterations,
            password_set_at=self._now(),
            must_change=must_change,
        ))
        # The password itself is never written here, and nor is anything derived from it. What the
        # history records is that this account's password was set, by whom, and whether the holder
        # still has to replace it.
        self._audit(
            company_id=user.company_id, entity_type="user_auth", entity_id=user.user_id,
            action="PASSWORD_RESET" if existed else "PASSWORD_SET", actor=actor,
            old_value={"password_set": existed},
            new_value={"password_set": True, "must_change": must_change},
            reason=reason,
        )
        # A one-time password still waiting in somebody's inbox dies here (v2.9): the account has
        # just been given a password on purpose, and an older email must not be able to undo it.
        waiting = self.repo.newest_password_reset(user.email)
        if waiting is not None and waiting.opens_at(self._now()):
            self.repo.update_password_reset(waiting.request_id, expires_at=self._now())

    def password_change_required(self, email: str) -> bool:
        credential = self.repo.get_user_credential(email)
        return credential is not None and credential.must_change

    def change_own_password(self, email: str, current_password: str, new_password: str) -> None:
        """The customer replacing their own password. Proving the old one is part of it."""
        credential = self.repo.get_user_credential(email)
        if credential is None or not verify_password(
            current_password,
            password_hash=credential.password_hash,
            password_salt=credential.password_salt,
            password_iterations=credential.password_iterations,
        ):
            raise SignInRefused("that is not the current password for this account")
        if new_password == current_password:
            raise ConfigurationError("the new password has to be a different one")
        user = self.repo.find_user_by_email(email)
        if user is None:
            raise SignInRefused("that email and password do not open an account")
        self.set_user_password(
            user.email, new_password, actor=normalise_email(user.email),
            reason="Password changed by the account holder", must_change=False,
        )

    def sign_in(self, email: str, password: str, *, at: datetime | None = None) -> RuntimeAccess:
        """Email and password in, the signed-in customer's entitlement out.

        The password is checked first and refused with one message whatever went wrong. Only then
        does the entitlement get resolved, so the reasons that are a customer's own business - a
        contract that has run out, an entitlement without application access - are said only to
        somebody who has proved they hold the account.

        Every attempt leaves a row (v2.1), and all three endings are told apart: the pair opened
        no account, the pair was right but the entitlement was not, or they are in. Before this the
        store kept no trace of a sign-in at all, so "has this customer ever been here?" had only
        `must_change` to go on - one bit, set once, saying nothing about since.
        """
        credential = self.repo.get_user_credential(email)
        opened = credential is not None and verify_password(
            password,
            password_hash=credential.password_hash,
            password_salt=credential.password_salt,
            password_iterations=credential.password_iterations,
        )
        if not opened and credential is not None:
            # Not their own password. It may be the one-time password they were emailed (v2.9),
            # which becomes their password at this moment and has to be replaced before the
            # application opens - the same road a start password takes.
            opened = self._one_time_password_opens(credential, password, at=at)
        if not opened:
            # Which of the two it was, kept for Stefan and never said on the screen.
            self._record_sign_in(
                email=normalise_email(email), outcome=SIGN_IN_REFUSED, at=at,
                user_id="" if credential is None else credential.user_id,
                detail="no account with that address" if credential is None else "wrong password",
            )
            raise SignInRefused("that email and password do not open an account")
        try:
            access = self.resolve_user_access(credential.email, at=at)
        except PlatformAdminError as exc:
            # A real account that could not get in. Worth a call, which is why it is not filed
            # under the same word as a stranger guessing at addresses.
            self._record_sign_in(email=credential.email, outcome=SIGN_IN_BLOCKED, at=at,
                                 user_id=credential.user_id, detail=str(exc))
            raise
        self._record_sign_in(email=credential.email, outcome=SIGN_IN_OK, at=at,
                             user_id=access.user.user_id, company_id=access.company.company_id)
        return access

    # --- a forgotten password --------------------------------------------------------------------

    def request_password_reset(self, email: str, *, at: datetime | None = None) -> None:
        """Somebody pressed "Forgot your password?" and typed this address.

        Returns nothing and raises nothing, whatever happened: the screen says one sentence for
        every outcome (`password_reset.SAID_ON_THE_SCREEN`), and the outcome is written down for
        the Platform Admin. Why each rule is what it is, is in `password_reset`.
        """
        from . import password_reset

        try:
            address = normalise_email(email)
            if "@" not in address or len(address) > 320:
                return
            now = _in_utc(self._now() if at is None else at)
            last = self.repo.newest_password_reset(address)
            if last is not None and now - last.requested_at < password_reset.WAIT_BETWEEN:
                return
            user = self.repo.find_user_by_email(address)
            made = dict(request_id=str(uuid4()), email=address, requested_at=now)
            if user is None:
                self.repo.add_password_reset(PasswordReset(
                    **made, outcome=RESET_UNKNOWN, detail="no account with that address"))
                return
            made.update(user_id=user.user_id, company_id=user.company_id)
            if not user.active:
                request = PasswordReset(**made, outcome=RESET_USER_OFF)
                self.repo.add_password_reset(request)
                self._in_the_background(lambda: self._tell_the_admin(request, user))
                return
            if self.repo.get_user_credential(address) is None:
                request = PasswordReset(**made, outcome=RESET_NO_PASSWORD_YET)
                self.repo.add_password_reset(request)
                self._in_the_background(lambda: self._tell_the_admin(request, user))
                return
            password = one_time_password()
            digest = hash_password(password)
            request = PasswordReset(
                **made, outcome=RESET_SENT, password_hash=digest.password_hash,
                password_salt=digest.password_salt,
                password_iterations=digest.password_iterations,
                expires_at=now + password_reset.VALID_FOR)
            self.repo.add_password_reset(request)
            self._in_the_background(lambda: self._email_the_one_time_password(
                request, user, password))
        except Exception:  # noqa: BLE001 - the screen says one thing; the reason is for the log
            log.exception("a password request could not be handled (%s)", email)

    def _email_the_one_time_password(self, request: PasswordReset, user: UserAccess,
                                     password: str) -> None:
        """Send it to the user, write down whether it went, then tell the Platform Admin which."""
        from raw_material_forecasting import mail
        from . import password_reset

        sent = mail.mailer_for(self.repo).send(
            [user.email], subject=password_reset.SUBJECT,
            body=password_reset.body(name=user.name, email=user.email, password=password,
                                     address=_application_address()),
            purpose=password_reset.PURPOSE, sent_by="Forgot password",
            company_id=user.company_id)
        if sent.status != mail.ACCEPTED:
            # Nobody holds this one-time password, so it must not be left able to open anything.
            request = replace(request, outcome=RESET_MAIL_FAILED, detail=sent.error[:500])
            self.repo.update_password_reset(
                request.request_id, outcome=request.outcome, detail=request.detail,
                password_hash="", password_salt="", password_iterations=0)
        self._tell_the_admin(request, user)

    def _tell_the_admin(self, request: PasswordReset, user: UserAccess) -> None:
        from raw_material_forecasting import mail
        from . import password_reset, sign_in_alert

        company = self.repo.get_company(user.company_id) if user.company_id else None
        who = user.name or user.email
        company_name = company.name if company else ""
        mail.mailer_for(self.repo).send(
            [sign_in_alert.recipient()],
            subject=password_reset.notice_subject(request, who=who, company=company_name),
            body=password_reset.notice_body(request, who=who, company=company_name),
            purpose=password_reset.NOTICE_PURPOSE, sent_by="Forgot password",
            company_id=user.company_id)

    def _in_the_background(self, work) -> None:
        """Off the screen's own thread, for the reasons `_alert_about` gives. Inline in a test."""
        def go() -> None:
            try:
                work()
            except Exception:  # noqa: BLE001 - nobody is waiting for this and nobody may be hurt
                log.exception("a password request email could not be sent")

        if self._alerts_inline:
            go()
            return
        threading.Thread(target=go, name="password-reset", daemon=True).start()

    def _one_time_password_opens(self, credential: UserCredential, password: str, *,
                                 at: datetime | None) -> bool:
        """Whether this is the live one-time password for the account - and if so, spend it.

        Spending it is what makes it the account's password: written into `UserCredential` with
        `must_change`, so the application stops at "Choose your own password" exactly as it does
        for a start password, and the password the user had forgotten stops working here.
        """
        try:
            now = _in_utc(self._now() if at is None else at)
            request = self.repo.newest_password_reset(credential.email)
            if request is None or not request.opens_at(now):
                return False
            if not verify_password(password, password_hash=request.password_hash,
                                   password_salt=request.password_salt,
                                   password_iterations=request.password_iterations):
                return False
            self.repo.set_user_credential(UserCredential(
                email=credential.email, user_id=credential.user_id,
                password_hash=request.password_hash, password_salt=request.password_salt,
                password_iterations=request.password_iterations,
                password_set_at=now, must_change=True))
            self.repo.update_password_reset(request.request_id, outcome=RESET_USED, used_at=now)
            self._audit(
                company_id=request.company_id, entity_type="user_auth",
                entity_id=credential.user_id, action="PASSWORD_RESET", actor="Forgot password",
                old_value={"password_set": True},
                new_value={"password_set": True, "must_change": True},
                reason="One-time password asked for on the sign-in page, and used")
            return True
        except Exception:  # noqa: BLE001 - a store that will not answer is a refusal, not a crash
            log.exception("a one-time password could not be checked (%s)", credential.email)
            return False

    def list_password_resets(self, *, limit: int = 200) -> list[PasswordReset]:
        return self.repo.list_password_resets(limit=limit)

    # --- what a customer did ---------------------------------------------------------------------

    def _record_sign_in(self, *, email: str, outcome: str, at: datetime | None,
                        company_id: str = "", user_id: str = "", detail: str = "") -> None:
        """Write the attempt down, and never let the writing decide whether the door opens.

        The store is one Supabase project shared by eight of them, and it has refused a connection
        before now (23 November 2026, fifteen clients). A usage log is evidence; a customer getting
        into the application they pay for is the product. So a failure here is a line in the log
        and the sign-in carries on - including a failure to record a *refusal*, which must not turn
        into a second, different-looking refusal for whoever is typing.
        """
        when = _in_utc(self._now() if at is None else at)
        record = SignIn(
            sign_in_id=str(uuid4()), email=normalise_email(email), outcome=outcome,
            happened_at=when, company_id=company_id, user_id=user_id,
            detail=str(detail or "")[:500],
        )
        try:
            self.repo.record_sign_in(record)
        except Exception:  # noqa: BLE001 - see the docstring: evidence never blocks the product
            log.exception("a sign-in could not be recorded (%s, %s)", email, outcome)
            # No row, so no alert: the rules count rows, and "the first time ever" asked of a
            # store that did not take this one would say so again on the next sign-in.
            return
        self._alert_about(record)

    def _alert_about(self, record: SignIn) -> None:
        """Tell Stefan, where this attempt is one of the four worth telling him about.

        Decided here and sent on a thread. Sending is a call to Microsoft Graph - a token, then
        the message - and the customer is standing at the sign-in screen while it happens. A
        second or two of somebody else's email is not theirs to wait for, and an email that fails
        to send must never be the reason a sign-in fails.

        Everything in here is inside the try. The rules read the store, the words read the user
        and the company, and not one of those lookups is allowed to turn into a refused sign-in.
        """
        from . import sign_in_alert

        try:
            if not sign_in_alert.switched_on():
                return
            refusals_recently = self.repo.count_sign_ins(
                email=record.email, outcome=SIGN_IN_REFUSED,
                since=record.happened_at - sign_in_alert.GUESSING_WINDOW)
            kind = sign_in_alert.kind_of_alert(
                record,
                successes_ever=self.repo.count_sign_ins(
                    email=record.email, outcome=SIGN_IN_OK),
                successes_today=self.repo.count_sign_ins(
                    email=record.email, outcome=SIGN_IN_OK,
                    since=working_day_began(record.happened_at)),
                blocks_today=self.repo.count_sign_ins(
                    email=record.email, outcome=SIGN_IN_BLOCKED,
                    since=working_day_began(record.happened_at)),
                refusals_recently=refusals_recently,
            )
            if kind is None:
                return
            user = self.repo.find_user_by_email(record.email)
            company = self.repo.get_company(record.company_id) if record.company_id else None
            if company is None and user is not None and user.company_id:
                company = self.repo.get_company(user.company_id)
            who = (user.name if user and user.name else record.email)
            company_name = company.name if company else ""
            message = dict(
                subject=sign_in_alert.subject(kind, who=who, company=company_name),
                body=sign_in_alert.body(
                    kind, record, who=who, company=company_name,
                    zone=working_day_zone(), refusals_recently=refusals_recently,
                    address=_application_address()),
                purpose=sign_in_alert.PURPOSE,
                sent_by="Sign-in watch",
                company_id=record.company_id or (company.company_id if company else ""),
            )
            self._send_in_the_background([sign_in_alert.recipient()], message)
        except Exception:  # noqa: BLE001 - an alert never costs a customer their sign-in
            log.exception("a sign-in alert could not be prepared (%s)", record.email)

    def _send_in_the_background(self, recipients: list[str], message: dict) -> None:
        def go() -> None:
            try:
                from raw_material_forecasting import mail

                mail.mailer_for(self.repo).send(recipients, **message)
            except Exception:  # noqa: BLE001 - nobody is waiting for this and nobody may be hurt
                log.exception("a sign-in alert could not be sent")

        if self._alerts_inline:
            go()
            return
        threading.Thread(target=go, name="sign-in-alert", daemon=True).start()

    def record_page_view(self, *, email: str, page: str, company_id: str = "",
                         user_id: str = "", at: datetime | None = None) -> None:
        """A signed-in reader arrived at a page. Swallows its own failure, as above.

        What counts as arriving is `app.py`'s decision, not this one's: Streamlit reruns the whole
        script on every click, and the rule that turns that into one row per visit is written
        beside the navigation that knows when the page changed.
        """
        when = _in_utc(self._now() if at is None else at)
        try:
            self.repo.record_page_view(PageView(
                view_id=str(uuid4()), email=normalise_email(email), page=str(page),
                opened_at=when, company_id=company_id, user_id=user_id,
            ))
        except Exception:  # noqa: BLE001
            log.exception("a page view could not be recorded (%s, %s)", email, page)

    def list_sign_ins(self, *, limit: int = 400, company_id: str | None = None,
                      email: str | None = None) -> list[SignIn]:
        return self.repo.list_sign_ins(limit=limit, company_id=company_id, email=email)

    def last_sign_in_by_email(self, company_id: str | None = None) -> dict[str, datetime]:
        return self.repo.last_sign_in_by_email(company_id)

    def sign_in_counts_since(self, since: datetime) -> dict[str, int]:
        return self.repo.sign_in_counts_since(since)

    def page_view_counts(self, *, since: datetime | None = None, company_id: str | None = None):
        return self.repo.page_view_counts(since=since, company_id=company_id)

    def readers_here_now(self, *, at: datetime | None = None,
                         within: timedelta = STILL_HERE) -> list[PageView]:
        """Who is in the application now, as far as it is possible to know.

        It is not possible to know exactly. There is no logout event to wait for - a customer
        closes the tab and the server is told nothing - and the signed-in address lives in one
        Streamlit session's memory, which no other process can read. So this is the honest answer
        to "is anybody logged in": the last page each reader opened, where that was within the
        last quarter of an hour. Somebody who signed in and walked away is listed until the window
        passes; somebody reading one long page without touching it is listed too, because holding
        a page writes a fresh row every so often.
        """
        now = self._now() if at is None else at
        newest: dict[str, PageView] = {}
        for view in self.repo.list_page_views(since=now - within, limit=600):
            held = newest.get(view.email)
            if held is None or view.opened_at > held.opened_at:
                newest[view.email] = view
        return sorted(newest.values(), key=lambda v: v.opened_at, reverse=True)

    def create_user(self, user: UserAccess, *, actor: str, reason: str) -> UserAccess:
        """Name a person at a customer. They see what the customer holds - see `resolve_user_access`.

        The scope that arrives is REPLACED rather than checked. A user follows the subscription,
        so there is one answer and this writes it down: a row that said anything else would be a
        record of a rule the application no longer has.
        """
        self._who_and_why(actor, reason)
        # The company must hold something, today or from a day yet to come (v1.2.139): an account
        # is prepared before its first day, not on it. This raises where it holds nothing.
        self.scope_held_or_to_come(user.company_id)
        user = replace(user, scope=ALL_OF_THE_COMPANYS)
        old = self.repo.get_user(user.user_id)
        self.repo.upsert_user(user)
        self._audit(
            company_id=user.company_id, entity_type="user", entity_id=user.user_id,
            action="UPDATE" if old else "CREATE", actor=actor, old_value=old,
            new_value=user, reason=reason,
        )
        return user

    def set_approved_domains(self, company_id: str, domains: set[str], *, actor: str, reason: str) -> set[str]:
        self._who_and_why(actor, reason)
        if not self.repo.get_company(company_id):
            raise ConfigurationError(f"unknown company: {company_id}")
        normalized = {d.strip().lower() for d in domains if d.strip()}
        old = self.repo.list_approved_domains(company_id)
        self.repo.replace_approved_domains(company_id, normalized)
        self._audit(
            company_id=company_id, entity_type="approved_domains", entity_id=company_id,
            action="SET", actor=actor, old_value=old, new_value=normalized, reason=reason,
        )
        return normalized

    def add_recipient(self, recipient: Recipient, *, actor: str, reason: str,
                      allow_external: bool = False, exception_reason: str | None = None) -> Recipient:
        self._who_and_why(actor, reason)
        if "@" not in recipient.email:
            raise RecipientDomainViolation("recipient email is invalid")
        domain = recipient.email.rsplit("@", 1)[1].strip().lower()
        approved = self.repo.list_approved_domains(recipient.company_id)
        is_approved = domain in approved
        saved = recipient
        if not is_approved:
            if not allow_external:
                raise RecipientDomainViolation("recipient email domain is not approved for this company")
            if not exception_reason or not exception_reason.strip():
                raise RecipientDomainViolation("external recipient exception requires an explicit reason")
            saved = replace(recipient, external_exception=True, exception_reason=exception_reason.strip())
        else:
            saved = replace(recipient, external_exception=False, exception_reason=None)
        old = self.repo.get_recipient(saved.recipient_id)
        self.repo.upsert_recipient(saved)
        self._audit(
            company_id=saved.company_id, entity_type="recipient", entity_id=saved.recipient_id,
            action="UPDATE" if old else "CREATE", actor=actor, old_value=old,
            new_value=saved, reason=reason,
        )
        return saved

    def save_delivery_profile(self, profile: DeliveryProfile, *, actor: str, reason: str) -> DeliveryProfile:
        self._who_and_why(actor, reason)
        parent = self.effective_company_scope(profile.company_id)
        if not scope_contains(parent, profile.scope):
            raise EntitlementViolation("delivery profile scope exceeds the company's effective entitlement")
        if not _dimension_allows(parent.delivery_frequencies, frozenset({profile.frequency})):
            raise EntitlementViolation("delivery frequency is not included in the company entitlement")
        if not _dimension_allows(parent.report_formats, profile.formats):
            raise EntitlementViolation("delivery format is not included in the company entitlement")
        if not _dimension_allows(parent.delivery_channels, profile.channels):
            raise EntitlementViolation("delivery channel is not included in the company entitlement")
        known_recipient_ids = {r.recipient_id for r in self.repo.list_recipients(profile.company_id)}
        if not profile.recipient_ids.issubset(known_recipient_ids):
            raise EntitlementViolation("delivery profile includes recipients outside the company")
        old = self.repo.get_delivery_profile(profile.profile_id)
        self.repo.upsert_delivery_profile(profile)
        self._audit(
            company_id=profile.company_id, entity_type="delivery_profile", entity_id=profile.profile_id,
            action="UPDATE" if old else "CREATE", actor=actor, old_value=old,
            new_value=profile, reason=reason,
        )
        return profile

    # What each kind of record is called in the change history, which of its fields names it, and
    # how it is written back. The three go together, so they are written together.
    _KINDS = {
        "Company": ("company", "company_id", "upsert_company"),
        "CommercialPackage": ("commercial_package", "package_id", "upsert_package"),
        "CompanyEntitlement": ("company_entitlement", "entitlement_id", "set_company_entitlement"),
        "TemporaryEntitlement": ("temporary_entitlement", "entitlement_id", "upsert_temporary_entitlement"),
        "Subscription": ("subscription", "subscription_id", "upsert_subscription"),
        "UserAccess": ("user", "user_id", "upsert_user"),
        "Recipient": ("recipient", "recipient_id", "upsert_recipient"),
        "DeliveryProfile": ("delivery_profile", "profile_id", "upsert_delivery_profile"),
    }

    def deactivate(self, record, *, actor: str, reason: str):
        """Switch a record off and keep the row. Platform Admin has no delete.

        Stefan, 31 October 2026, choosing what Delete means in the standard record structure. A
        company's entitlement, its users, its recipients and its deliveries all point at rows that
        have to stay readable, or the change history stops meaning anything.

        `switched_off` decides what off means for each kind - there is one of those, in `models`,
        read by the screens as well, so a row the page shows as off is a row this has switched off.

        Written straight to the store rather than through `create_company` and the rest: their
        checks exist to stop a scope being granted wider than the company's entitlement, and
        switching something off grants nothing. A delivery profile whose company entitlement has
        since narrowed could otherwise never be switched off, which is when you would want to.
        """
        self._who_and_why(actor, reason)
        kind = self._KINDS.get(type(record).__name__)
        if kind is None:
            raise ConfigurationError(f"no rule for switching off a {type(record).__name__}")
        entity_type, id_field, writer = kind
        now = self._now()
        off = switched_off(record, at=now)
        getattr(self.repo, writer)(off)
        self._audit(
            company_id=getattr(record, "company_id", "HTC"), entity_type=entity_type,
            entity_id=getattr(record, id_field), action="DEACTIVATE", actor=actor,
            old_value=record, new_value=off, reason=reason,
        )
        return off

    def list_audit(self, company_id: str | None = None) -> list[AuditRecord]:
        return self.repo.list_audit(company_id)
