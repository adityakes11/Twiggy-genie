import re
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Restaurant, User, UserToken
from app.schemas import EvalTokenInput, ProfileUpdateInput, SignupInput
from app.security import hash_password, token_digest, verify_password


TOKEN_LIFETIME = timedelta(days=30)
EVAL_ONLY_PASSWORD_HASH = "!eval-only-account!"
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class AccountError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


def normalize_email(email: str) -> str:
    normalized = email.strip().casefold()
    if not EMAIL_PATTERN.fullmatch(normalized):
        raise AccountError(422, "A valid email address is required")
    return normalized


def canonical_city(session: Session, city: str) -> str:
    normalized = city.strip()
    if not normalized:
        raise AccountError(422, "City is required")
    canonical = session.scalar(
        select(Restaurant.city)
        .where(func.lower(Restaurant.city) == normalized.casefold())
        .limit(1)
    )
    if canonical is None:
        raise AccountError(422, "City is not supported")
    return canonical


def profile_data(user: User) -> dict[str, object]:
    return {
        "id": user.id,
        "email": user.email,
        "address": user.address,
        "city": user.city,
        "latitude": user.latitude,
        "longitude": user.longitude,
        "diet": user.diet,
        "allergens": list(user.allergens),
        "default_budget": user.default_budget,
    }


def _create_token(session: Session, user: User) -> str:
    token = secrets.token_urlsafe(32)
    session.add(
        UserToken(
            user_id=user.id,
            token_hash=token_digest(token),
            created_at=datetime.now(timezone.utc),
            expires_at=datetime.now(timezone.utc) + TOKEN_LIFETIME,
        )
    )
    session.flush()
    return token


def signup(session: Session, payload: SignupInput) -> dict[str, object]:
    email = normalize_email(payload.email)
    if session.scalar(select(User.id).where(User.email == email)) is not None:
        raise AccountError(409, "An account with this email already exists")
    city = canonical_city(session, payload.city)
    user = User(
        email=email,
        password_hash=hash_password(payload.password),
        address=payload.address.strip(),
        city=city,
        latitude=payload.latitude,
        longitude=payload.longitude,
        diet=payload.diet,
        allergens=list(payload.allergens),
        default_budget=payload.default_budget,
    )
    session.add(user)
    try:
        session.flush()
    except IntegrityError as error:
        session.rollback()
        raise AccountError(409, "An account with this email already exists") from error
    token = _create_token(session, user)
    return {"token": token, "profile": profile_data(user)}


def login(session: Session, email: str, password: str) -> dict[str, object]:
    normalized_email = normalize_email(email)
    user = session.scalar(select(User).where(User.email == normalized_email))
    if user is None or not verify_password(password, user.password_hash):
        raise AccountError(401, "Email or password is incorrect")
    return {"token": _create_token(session, user), "profile": profile_data(user)}


def create_eval_user(session: Session, payload: EvalTokenInput) -> str:
    city = canonical_city(session, payload.city)
    user = User(
        email=f"eval+{secrets.token_hex(16)}@test.twiggy.invalid",
        password_hash=EVAL_ONLY_PASSWORD_HASH,
        city=city,
        diet=payload.diet,
        allergens=list(payload.allergens),
        default_budget=payload.budget,
    )
    session.add(user)
    session.flush()
    return _create_token(session, user)


def update_profile(session: Session, user: User, payload: ProfileUpdateInput) -> dict[str, object]:
    updates = payload.model_dump(exclude_unset=True)
    if "city" in updates and updates["city"] is not None:
        updates["city"] = canonical_city(session, updates["city"])
    if "allergens" in updates and updates["allergens"] is not None:
        updates["allergens"] = list(updates["allergens"])
    for field, value in updates.items():
        if value is not None or field in {"address", "latitude", "longitude"}:
            setattr(user, field, value)
    session.flush()
    return profile_data(user)
