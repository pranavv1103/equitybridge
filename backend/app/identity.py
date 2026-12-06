import base64
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import uuid4

from app.database import connect


VerificationStatus = Literal["pending", "under_review", "approved", "rejected"]
PASSWORD_ITERATIONS = 310_000
TOKEN_LIFETIME_SECONDS = 3_600
EMAIL_PATTERN = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$")


class AccountAlreadyExists(ValueError):
    pass


class AuthenticationFailed(ValueError):
    pass


class InvalidToken(ValueError):
    pass


class VerificationConflict(ValueError):
    pass


class InvestorNotFound(KeyError):
    pass


@dataclass(frozen=True)
class Investor:
    id: str
    email: str
    role: str
    kyc_status: str
    accreditation_status: str
    created_at: str

    def as_dict(self) -> dict[str, str]:
        return {
            "id": self.id,
            "email": self.email,
            "role": self.role,
            "kyc_status": self.kyc_status,
            "accreditation_status": self.accreditation_status,
            "created_at": self.created_at,
        }


class IdentityService:
    def __init__(
        self,
        database_path: Path,
        *,
        signing_secret: bytes | None = None,
        admin_emails: set[str] | None = None,
    ):
        self.database_path = Path(database_path)
        self.signing_secret = signing_secret or secrets.token_bytes(32)
        if len(self.signing_secret) < 32:
            raise ValueError("Token signing secret must contain at least 32 bytes")
        self.admin_emails = {email.strip().lower() for email in admin_emails or set()}
        self.initialize()

    def initialize(self) -> None:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(connect(self.database_path)) as connection:
            with connection:
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS investors (
                        investor_id TEXT PRIMARY KEY,
                        email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                        password_hash TEXT NOT NULL,
                        role TEXT NOT NULL CHECK (role IN ('investor', 'admin')),
                        kyc_status TEXT NOT NULL CHECK (kyc_status IN ('pending', 'under_review', 'approved', 'rejected')),
                        accreditation_status TEXT NOT NULL CHECK (accreditation_status IN ('pending', 'under_review', 'approved', 'rejected')),
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS verification_audit (
                        audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        actor_investor_id TEXT NOT NULL REFERENCES investors(investor_id),
                        target_investor_id TEXT NOT NULL REFERENCES investors(investor_id),
                        action TEXT NOT NULL,
                        previous_kyc_status TEXT NOT NULL,
                        previous_accreditation_status TEXT NOT NULL,
                        new_kyc_status TEXT NOT NULL,
                        new_accreditation_status TEXT NOT NULL,
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                    """
                )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS ix_investors_created ON investors(created_at, investor_id)"
                )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS ix_verification_audit_target ON verification_audit(target_investor_id, audit_id)"
                )

    def register(self, email: str, password: str) -> tuple[Investor, str]:
        normalized_email = email.strip().lower()
        self._validate_credentials(normalized_email, password)
        investor_id = uuid4().hex
        role = "admin" if normalized_email in self.admin_emails else "investor"
        password_hash = self._hash_password(password)

        with closing(connect(self.database_path)) as connection:
            try:
                with connection:
                    connection.execute(
                        """
                        INSERT INTO investors (
                            investor_id, email, password_hash, role,
                            kyc_status, accreditation_status
                        ) VALUES (?, ?, ?, ?, 'pending', 'pending')
                        """,
                        (investor_id, normalized_email, password_hash, role),
                    )
            except sqlite3.IntegrityError as error:
                raise AccountAlreadyExists("An account with this email already exists") from error

        investor = self.get_investor(investor_id)
        return investor, self._issue_token(investor)

    def authenticate(self, email: str, password: str) -> tuple[Investor, str]:
        normalized_email = email.strip().lower()
        with closing(connect(self.database_path)) as connection:
            row = connection.execute(
                "SELECT * FROM investors WHERE email = ? COLLATE NOCASE", (normalized_email,)
            ).fetchone()
        if row is None or not self._verify_password(password, row["password_hash"]):
            raise AuthenticationFailed("Email or password is incorrect")
        investor = self._investor_from_row(row)
        return investor, self._issue_token(investor)

    def authenticate_token(self, token: str) -> Investor:
        try:
            encoded_header, encoded_payload, encoded_signature = token.split(".")
            message = f"{encoded_header}.{encoded_payload}".encode("ascii")
            expected_signature = hmac.new(
                self.signing_secret, message, hashlib.sha256
            ).digest()
            supplied_signature = self._decode(encoded_signature)
            if not hmac.compare_digest(expected_signature, supplied_signature):
                raise InvalidToken("Invalid access token")
            payload = json.loads(self._decode(encoded_payload))
            if not isinstance(payload.get("exp"), int) or payload["exp"] <= int(time.time()):
                raise InvalidToken("Access token has expired")
            investor_id = payload.get("sub")
            if not isinstance(investor_id, str):
                raise InvalidToken("Invalid access token")
            return self.get_investor(investor_id)
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
            if isinstance(error, InvalidToken):
                raise
            raise InvalidToken("Invalid access token") from error

    def get_investor(self, investor_id: str) -> Investor:
        with closing(connect(self.database_path)) as connection:
            row = connection.execute(
                "SELECT * FROM investors WHERE investor_id = ?", (investor_id,)
            ).fetchone()
        if row is None:
            raise InvestorNotFound("Investor account not found")
        return self._investor_from_row(row)

    def list_investors(self, *, limit: int = 50, offset: int = 0) -> list[Investor]:
        with closing(connect(self.database_path)) as connection:
            rows = connection.execute(
                "SELECT * FROM investors ORDER BY created_at, investor_id LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
        return [self._investor_from_row(row) for row in rows]

    def request_verification(self, investor_id: str) -> Investor:
        with closing(connect(self.database_path)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                investor = self._investor_on(connection, investor_id)
                statuses = (investor.kyc_status, investor.accreditation_status)
                if statuses == ("under_review", "under_review"):
                    connection.commit()
                    return investor
                if "approved" in statuses:
                    raise VerificationConflict("Approved verification cannot be resubmitted")
                if "under_review" in statuses:
                    raise VerificationConflict("Verification statuses are inconsistent")

                connection.execute(
                    """
                    UPDATE investors
                    SET kyc_status = 'under_review',
                        accreditation_status = 'under_review',
                        updated_at = CURRENT_TIMESTAMP
                    WHERE investor_id = ?
                    """,
                    (investor_id,),
                )
                self._record_audit(
                    connection,
                    actor_id=investor_id,
                    target_id=investor_id,
                    action="verification_submitted",
                    previous=(investor.kyc_status, investor.accreditation_status),
                    new=("under_review", "under_review"),
                )
                updated = self._investor_on(connection, investor_id)
                connection.commit()
                return updated
            except Exception:
                connection.rollback()
                raise

    def review_verification(
        self,
        *,
        actor_id: str,
        target_id: str,
        kyc_status: Literal["approved", "rejected"],
        accreditation_status: Literal["approved", "rejected"],
    ) -> Investor:
        if kyc_status not in ("approved", "rejected") or accreditation_status not in (
            "approved",
            "rejected",
        ):
            raise ValueError("Review statuses must be approved or rejected")

        with closing(connect(self.database_path)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                actor = self._investor_on(connection, actor_id)
                if actor.role != "admin":
                    raise PermissionError("Administrator access is required")
                target = self._investor_on(connection, target_id)
                if target.role == "admin":
                    raise VerificationConflict("Administrator accounts cannot be reviewed")
                if (target.kyc_status, target.accreditation_status) != (
                    "under_review",
                    "under_review",
                ):
                    raise VerificationConflict("Investor has no submitted verification to review")

                connection.execute(
                    """
                    UPDATE investors
                    SET kyc_status = ?, accreditation_status = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE investor_id = ?
                    """,
                    (kyc_status, accreditation_status, target_id),
                )
                self._record_audit(
                    connection,
                    actor_id=actor_id,
                    target_id=target_id,
                    action="verification_reviewed",
                    previous=(target.kyc_status, target.accreditation_status),
                    new=(kyc_status, accreditation_status),
                )
                updated = self._investor_on(connection, target_id)
                connection.commit()
                return updated
            except Exception:
                connection.rollback()
                raise

    @staticmethod
    def _validate_credentials(email: str, password: str) -> None:
        if not EMAIL_PATTERN.fullmatch(email):
            raise ValueError("Enter a valid email address")
        if len(password) < 12:
            raise ValueError("Password must contain at least 12 characters")
        if len(password) > 256:
            raise ValueError("Password must contain no more than 256 characters")

    @staticmethod
    def _hash_password(password: str) -> str:
        salt = secrets.token_bytes(16)
        derived = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS
        )
        return "$".join(
            (
                "pbkdf2_sha256",
                str(PASSWORD_ITERATIONS),
                IdentityService._encode(salt),
                IdentityService._encode(derived),
            )
        )

    @staticmethod
    def _verify_password(password: str, password_hash: str) -> bool:
        try:
            algorithm, iterations, encoded_salt, encoded_hash = password_hash.split("$")
            if algorithm != "pbkdf2_sha256":
                return False
            derived = hashlib.pbkdf2_hmac(
                "sha256",
                password.encode("utf-8"),
                IdentityService._decode(encoded_salt),
                int(iterations),
            )
            return hmac.compare_digest(derived, IdentityService._decode(encoded_hash))
        except (ValueError, TypeError):
            return False

    def _issue_token(self, investor: Investor) -> str:
        header = self._encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
        payload = self._encode(
            json.dumps(
                {"sub": investor.id, "exp": int(time.time()) + TOKEN_LIFETIME_SECONDS},
                separators=(",", ":"),
            ).encode()
        )
        message = f"{header}.{payload}".encode("ascii")
        signature = hmac.new(self.signing_secret, message, hashlib.sha256).digest()
        return f"{header}.{payload}.{self._encode(signature)}"

    @staticmethod
    def _encode(value: bytes) -> str:
        return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")

    @staticmethod
    def _decode(value: str) -> bytes:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))

    @staticmethod
    def _investor_from_row(row: sqlite3.Row) -> Investor:
        return Investor(
            id=row["investor_id"],
            email=row["email"],
            role=row["role"],
            kyc_status=row["kyc_status"],
            accreditation_status=row["accreditation_status"],
            created_at=row["created_at"],
        )

    @staticmethod
    def _investor_on(connection: sqlite3.Connection, investor_id: str) -> Investor:
        row = connection.execute(
            "SELECT * FROM investors WHERE investor_id = ?", (investor_id,)
        ).fetchone()
        if row is None:
            raise InvestorNotFound("Investor account not found")
        return IdentityService._investor_from_row(row)

    @staticmethod
    def _record_audit(
        connection: sqlite3.Connection,
        *,
        actor_id: str,
        target_id: str,
        action: str,
        previous: tuple[str, str],
        new: tuple[str, str],
    ) -> None:
        connection.execute(
            """
            INSERT INTO verification_audit (
                actor_investor_id, target_investor_id, action,
                previous_kyc_status, previous_accreditation_status,
                new_kyc_status, new_accreditation_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (actor_id, target_id, action, *previous, *new),
        )