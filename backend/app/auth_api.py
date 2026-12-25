from fastapi import APIRouter, Depends, FastAPI, HTTPException
from sqlalchemy.orm import Session

from app.accounts import (
    AccountError,
    create_eval_user,
    login,
    profile_data,
    signup,
    update_profile,
)
from app.api import get_current_user, get_db
from app.models import User
from app.schemas import (
    AuthTokenOutput,
    EvalTokenInput,
    EvalTokenOutput,
    LoginInput,
    ProfileOutput,
    ProfileUpdateInput,
    SignupInput,
)


def register_auth_routes(app: FastAPI) -> None:
    router = APIRouter(prefix="/api")

    @router.post("/auth/signup", response_model=AuthTokenOutput, status_code=201)
    def create_account(
        body: SignupInput,
        session: Session = Depends(get_db),
    ):
        try:
            return signup(session, body)
        except AccountError as error:
            raise HTTPException(error.status_code, error.detail) from error

    @router.post("/auth/login", response_model=AuthTokenOutput)
    def authenticate_account(
        body: LoginInput,
        session: Session = Depends(get_db),
    ):
        try:
            return login(session, body.email, body.password)
        except AccountError as error:
            raise HTTPException(error.status_code, error.detail) from error

    @router.get("/profile", response_model=ProfileOutput)
    def read_profile(user: User = Depends(get_current_user)):
        return profile_data(user)

    @router.patch("/profile", response_model=ProfileOutput)
    def edit_profile(
        body: ProfileUpdateInput,
        session: Session = Depends(get_db),
        user: User = Depends(get_current_user),
    ):
        try:
            return update_profile(session, user, body)
        except AccountError as error:
            raise HTTPException(error.status_code, error.detail) from error

    @router.post("/eval/token", response_model=EvalTokenOutput)
    def create_evaluation_token(
        body: EvalTokenInput,
        session: Session = Depends(get_db),
    ):
        try:
            return {"token": create_eval_user(session, body)}
        except AccountError as error:
            raise HTTPException(error.status_code, error.detail) from error

    app.include_router(router)
