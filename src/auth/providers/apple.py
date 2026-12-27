"""src/auth/providers/apple.py — Sign in with Apple OAuth 2.0 프로바이더 (v14).

Apple은 client_secret을 .p8 키로 서명한 ES256 JWT로 만든다(짧은 만료). 콜백은 form_post(POST).
응답의 id_token(JWT)에 sub/email이 들어 있어 별도 userinfo 엔드포인트가 없다.
키 미설정/라이브러리 미설치 시 is_configured=False → 버튼 비노출(가짜 활성 금지).

오너 액션: Apple Developer에서 Services ID(APPLE_CLIENT_ID), Team ID(APPLE_TEAM_ID),
Key ID(APPLE_KEY_ID), .p8 개인키(APPLE_PRIVATE_KEY) 발급/설정. (또는 미리 만든 APPLE_CLIENT_SECRET.)
"""
from __future__ import annotations

import hashlib
import os
import secrets
from functools import lru_cache
import time
from urllib.parse import urlencode

import requests


_ISSUER = "https://appleid.apple.com"


@lru_cache(maxsize=1)
def _apple_keys():
    import jwt
    return jwt.PyJWKClient(_ISSUER + "/auth/keys", timeout=5)


def _nonce(state: str) -> str:
    return hashlib.sha256(state.encode()).hexdigest()


class AppleProvider:
    """Sign in with Apple 프로바이더."""

    name = "apple"

    _AUTH_URL = "https://appleid.apple.com/auth/authorize"
    _TOKEN_URL = "https://appleid.apple.com/auth/token"

    def __init__(self) -> None:
        self.client_id = os.getenv("APPLE_CLIENT_ID", "").strip()          # Services ID
        self.team_id = os.getenv("APPLE_TEAM_ID", "").strip()
        self.key_id = os.getenv("APPLE_KEY_ID", "").strip()
        # 개행이 \n 으로 인코딩돼 들어올 수 있어 복원
        self.private_key = os.getenv("APPLE_PRIVATE_KEY", "").strip().replace("\\n", "\n")
        # 미리 계산한 client_secret(JWT)을 직접 줄 수도 있음(선택)
        self.client_secret_env = os.getenv("APPLE_CLIENT_SECRET", "").strip()

    @property
    def is_configured(self) -> bool:
        if not self.client_id:
            return False
        if self.client_secret_env:
            return True
        return bool(self.team_id and self.key_id and self.private_key)

    # 호환용 속성(_oauth_runtime이 client_secret을 읽음) — 실제 시크릿은 JWT라 노출 안 함
    @property
    def client_secret(self) -> str:
        return self.client_secret_env or ("(.p8 키로 생성)" if (self.team_id and self.key_id and self.private_key) else "")

    def _build_client_secret(self) -> str:
        if self.client_secret_env:
            return self.client_secret_env
        import jwt  # PyJWT (ES256은 cryptography 필요)
        now = int(time.time())
        payload = {
            "iss": self.team_id,
            "iat": now,
            "exp": now + 3600,
            "aud": "https://appleid.apple.com",
            "sub": self.client_id,
        }
        return jwt.encode(payload, self.private_key, algorithm="ES256", headers={"kid": self.key_id, "alg": "ES256"})

    def get_authorize_url(self, state: str, redirect_uri: str) -> str:
        params = {
            "response_type": "code",
            "response_mode": "form_post",   # Apple은 콜백을 POST로 보냄
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "state": state,
            "nonce": _nonce(state),
            "scope": "name email",
        }
        return f"{self._AUTH_URL}?{urlencode(params)}"

    def exchange_code(self, code: str, redirect_uri: str) -> dict:
        """인가 코드 → 토큰. id_token(JWT)을 access_token 슬롯에 매핑(흐름 호환)."""
        try:
            data = {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": self.client_id,
                "client_secret": self._build_client_secret(),
            }
            r = requests.post(self._TOKEN_URL, data=data, timeout=10)
            r.raise_for_status()
            js = r.json()
            # Apple 토큰 응답엔 불투명 access_token과 JWT id_token이 **항상 같이** 온다.
            #   사용자 정보(sub·email)는 id_token에만 있으므로, access_token이 있어도 id_token으로 덮는다
            #   (예전엔 access_token이 없을 때만 매핑해, 디코드가 터져 「사용자 정보 조회 실패」로 끝났다).
            if not isinstance(js, dict) or not js.get("id_token"):
                return {"error": "Apple 로그인 정보를 받지 못했습니다."}
            js["apple_access_token"] = js.get("access_token", "")
            js["access_token"] = js["id_token"]
            return js
        except Exception:
            return {"error": "Apple 로그인에 실패했습니다. 다시 시도하세요."}

    _REVOKE_URL = "https://appleid.apple.com/auth/revoke"

    def revoke(self, token: str, hint: str = "refresh_token") -> dict:
        """오너 11-26 오후 ④ — 계정 삭제 때 애플 토큰 폐기. 200이면 ok. 실패는 응답 원문 그대로."""
        if not self.is_configured:
            return {"ok": False, "error": "애플 로그인 키가 설정돼 있지 않아요(APPLE_*)"}
        try:
            r = requests.post(self._REVOKE_URL, data={"client_id": self.client_id, "client_secret": self._build_client_secret(),
                                                     "token": token, "token_type_hint": hint}, timeout=10)
            if r.status_code == 200:
                return {"ok": True}
            return {"ok": False, "error": f"HTTP {r.status_code} {r.text[:200]}"}
        except Exception as exc:                                    # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:160]}"}

    def get_user_info(self, access_token: str, *, state: str) -> dict:
        """Apple 공개키로 검증한 현재 로그인 요청의 ID 토큰만 사용한다."""
        import jwt

        invalid = {"error": "Apple 로그인 정보를 확인하지 못했습니다."}
        if not self.client_id or not state:
            return invalid
        try:
            header = jwt.get_unverified_header(access_token)
            if header.get("alg") != "RS256" or not header.get("kid"):
                return invalid
            key = _apple_keys().get_signing_key_from_jwt(access_token)
            claims = jwt.decode(
                access_token, key.key, algorithms=["RS256"], issuer=_ISSUER, audience=self.client_id,
                options={"require": ["iss", "aud", "exp", "iat", "sub", "nonce"]},
            )
            if not secrets.compare_digest(claims["nonce"], _nonce(state)):
                return invalid
            if not isinstance(claims["sub"], str) or not claims["sub"].strip():
                return invalid
            email = claims.get("email") or ""
            if not isinstance(email, str):
                return invalid
            return {
                "provider_user_id": claims["sub"],
                "email": email,
                "email_verified": claims.get("email_verified") in (True, "true"),
                "name": "",
                "avatar_url": "",
                "provider": "apple",
            }
        except Exception:
            # 인증 코드, 토큰, 키 조회 오류 원문은 화면과 로그에 남기지 않는다.
            return invalid
