from app import create_app
from app.extensions import db

app = create_app()


@app.shell_context_processor
def shell_context():
    from app.models import (
        AuditLog,
        ConsentRecord,
        Customer,
        CustomerProfile,
        DailyQr,
        IdempotencyKey,
        LoyaltyProgram,
        Message,
        ReferralAward,
        RefreshToken,
        Reward,
        Salon,
        Staff,
        StampLedger,
        Visit,
    )

    return {
        "db": db,
        "Salon": Salon,
        "Staff": Staff,
        "Customer": Customer,
        "CustomerProfile": CustomerProfile,
        "ConsentRecord": ConsentRecord,
        "LoyaltyProgram": LoyaltyProgram,
        "DailyQr": DailyQr,
        "Visit": Visit,
        "StampLedger": StampLedger,
        "ReferralAward": ReferralAward,
        "Reward": Reward,
        "Message": Message,
        "IdempotencyKey": IdempotencyKey,
        "RefreshToken": RefreshToken,
        "AuditLog": AuditLog,
    }
