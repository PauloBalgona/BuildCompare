from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer


TEAM_INVITE_MAX_AGE = 7 * 24 * 60 * 60


def generate_team_invite_token(secret_key, user_id, owner_id, auth_version):
    serializer = URLSafeTimedSerializer(secret_key)
    return serializer.dumps(
        {
            "user_id": user_id,
            "owner_id": owner_id,
            "auth_version": auth_version,
        },
        salt="team-invitation-salt",
    )


def verify_team_invite_token(secret_key, token):
    serializer = URLSafeTimedSerializer(secret_key)
    try:
        payload = serializer.loads(
            token,
            salt="team-invitation-salt",
            max_age=TEAM_INVITE_MAX_AGE,
        )
    except (BadSignature, SignatureExpired):
        return None

    if not isinstance(payload, dict):
        return None
    user_id = payload.get("user_id")
    owner_id = payload.get("owner_id")
    auth_version = payload.get("auth_version")
    if (
        not isinstance(user_id, int)
        or user_id < 1
        or not isinstance(owner_id, int)
        or owner_id < 1
        or not isinstance(auth_version, int)
        or auth_version < 0
    ):
        return None
    return user_id, owner_id, auth_version
