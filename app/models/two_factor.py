"""Requests and responses of two-factor sign-in: turning it on and off in Settings, and
finishing a sign-in with a code."""

from datetime import datetime

from pydantic import BaseModel, Field

CODE_FIELD_LENGTH: int = 32
"""Longest code accepted, with room for the spaces and dashes people type in one."""


class TwoFactorStatus(BaseModel):
    """Whether the account signs in with a second factor, as Settings shows it."""

    available: bool = Field(
        description="Whether this server can turn two-factor sign-in on: it needs the "
        "encryption key the authenticator secret is stored under."
    )
    enabled: bool = Field(description="Whether signing in asks for a code after the first step.")
    enabled_at: datetime | None = Field(
        default=None, description="When it was turned on; null while it is off."
    )
    recovery_codes_left: int = Field(
        default=0, description="Unused recovery codes; 0 while it is off."
    )
    recovery_ready_at: datetime | None = Field(
        default=None,
        description="When a recovery by email, asked for to turn it off, starts working; "
        "null when none is in progress.",
    )


class TwoFactorSetup(BaseModel):
    """A new authenticator secret to scan, kept until a code from it confirms the setup."""

    secret: str = Field(
        description="The secret in base32, for typing into an authenticator app that cannot "
        "scan the QR code."
    )
    uri: str = Field(description="The otpauth:// link the QR code carries.")


class TwoFactorCode(BaseModel):
    """A code from the authenticator app, or a recovery code where one is accepted."""

    code: str = Field(
        min_length=6,
        max_length=CODE_FIELD_LENGTH,
        description="Six digits from the authenticator app, or a recovery code.",
    )


class TwoFactorEnable(BaseModel):
    """The code that confirms the authenticator app has the new secret."""

    code: str = Field(
        min_length=6,
        max_length=CODE_FIELD_LENGTH,
        description="Six digits the authenticator app shows for PyQxel.",
    )
    sign_out_other_devices: bool = Field(
        default=False,
        description="Whether to sign out every other browser and app signed in to the "
        "account, which must then sign in again with a code. Script keys keep working.",
    )


class RecoveryCodes(BaseModel):
    """New recovery codes, shown this once."""

    recovery_codes: list[str] = Field(
        description="Each signs in once in place of an authenticator code."
    )
    signed_out: int = Field(
        default=0, description="Other devices signed out as two-factor sign-in was turned on."
    )


class TwoFactorSignIn(BaseModel):
    """A sign-in waiting for its code, and the code."""

    token: str = Field(min_length=20, max_length=128, description="The token the first step gave.")
    code: str = Field(
        min_length=6,
        max_length=CODE_FIELD_LENGTH,
        description="Six digits from the authenticator app, or a recovery code.",
    )


class TwoFactorSignedIn(BaseModel):
    """A finished two-factor sign-in: an API key, or for the native app's sign-in in the
    system browser, the link that hands the app its one-time code."""

    key: str | None = Field(
        default=None, description="The new API key, shown this once; null for the app's link."
    )
    email: str = Field(description="The account's email address.")
    next: str = Field(default="/", description="The page to open once signed in.")
    app_link: str | None = Field(
        default=None,
        description="A pyqxel://signin link to open, which finishes the native app's sign-in "
        "with a one-time code; null when the key is given here.",
    )
    recovery_codes_left: int | None = Field(
        default=None,
        description="Recovery codes left, when a recovery code signed in; null otherwise.",
    )
    recovery_codes: list[str] | None = Field(
        default=None,
        description="A new set of recovery codes, shown this once, when the last one was "
        "just used; null otherwise.",
    )


class RecoveryAsk(BaseModel):
    """A sign-in waiting for its code, whose owner lost both the phone and the codes."""

    token: str = Field(min_length=20, max_length=128, description="The token the first step gave.")


class RecoveryAsked(BaseModel):
    """A recovery by email asked for."""

    message: str = Field(description="What happens next.")
    ready_at: datetime = Field(description="When the emailed link starts working.")


class RecoveryLink(BaseModel):
    """The token of an emailed recovery link, to finish or to cancel."""

    token: str = Field(min_length=20, max_length=128, description="The link's token.")


class RecoveryResult(BaseModel):
    """What using a recovery link did."""

    message: str = Field(description="What happened, and what to do next.")
