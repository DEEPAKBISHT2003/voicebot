import asyncio
import datetime
from tortoise import Tortoise

from services.copilot.src.core.config import Settings
from services.auth.src.models.user import UserModel, UserSessionModel


async def promote(email: str):
    db_url = Settings.DATABASE_URL

    if not db_url:
        raise RuntimeError("DATABASE_URL is not configured.")

    print("Database:", db_url.split("://")[0])

    await Tortoise.init(
        db_url=db_url,
        modules={"models": ["services.auth.src.models.user"]}
    )

    try:
        user = await UserModel.get_or_none(email=email.strip().lower())

        if not user:
            print("User not found:", email)
            return

        print("Found:", user.email)
        print("Current role:", user.role)

        if user.role == "SUPERADMIN":
            print("Already SUPERADMIN.")
            return

        if user.role != "ADMIN":
            raise RuntimeError(
                f"Expected ADMIN account, found {user.role}. Aborting."
            )

        confirm = input(
            f"Promote {user.email} from ADMIN to SUPERADMIN? (yes/no): "
        )

        if confirm.strip().lower() != "yes":
            print("Operation cancelled.")
            return

        user.role = "SUPERADMIN"
        await user.save(update_fields=["role", "updated_at"])

        now = datetime.datetime.now(datetime.timezone.utc)

        revoked = await UserSessionModel.filter(
            user_id=user.id,
            is_active=True
        ).update(
            is_active=False,
            logout_at=now
        )

        print(f"Successfully promoted {user.email} to SUPERADMIN.")
        print(f"Revoked active sessions: {revoked}")

    finally:
        await Tortoise.close_connections()


if __name__ == "__main__":
    asyncio.run(promote("ankitappz@email.com"))
