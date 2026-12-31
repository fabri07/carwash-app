"""Servicios de aplicación — FASE-3-CONTRATO §4.

Los casos de uso del dominio, sin HTTP (X2): cada endpoint llega en su fase (F4–F7). Todos se
construyen con `(session, tenant_id, actor_user_id)`, hacen `flush` (nunca `commit`) dentro de
la transacción del llamador y levantan excepciones del dominio o de `errors.py`.
"""

from app.application.services._payments import PaymentInput
from app.application.services.agenda_service import (
    AgendaService,
    Availability,
    BlockCreated,
    LocalRange,
)
from app.application.services.booking_inbox_service import BookingInboxService
from app.application.services.booking_service import (
    BookingService,
    DepositConfirmation,
    InboxDeposit,
    Rescheduled,
)
from app.application.services.cash_service import CashService
from app.application.services.catalog_service import CatalogService, check_price
from app.application.services.consent_service import ConsentService
from app.application.services.crm_service import CrmService
from app.application.services.customer_service import (
    CustomerResolution,
    CustomerService,
    VehicleResolution,
    VehicleService,
)
from app.application.services.deposit_resolution_service import DepositResolutionService
from app.application.services.expense_service import ExpenseService, WithdrawalService
from app.application.services.job_service import JobService, RetroPayment
from app.application.services.loyalty_reports import LoyaltyReportService
from app.application.services.loyalty_service import (
    CardView,
    CustomerLoyalty,
    LoyaltyService,
    PromoRule,
)
from app.application.services.notification_admin import NotificationAdminService
from app.application.services.operation_service import (
    DayView,
    JobDetail,
    ManualBooking,
    ManualDeposit,
    OperationService,
)
from app.application.services.quote_service import QuoteService
from app.application.services.result_service import ResultService
from app.application.services.staff_service import EmployeeService, StaffPaymentService
from app.application.services.whatsapp_service import WhatsappService

__all__ = [
    "AgendaService",
    "Availability",
    "BlockCreated",
    "LocalRange",
    "LoyaltyReportService",
    "LoyaltyService",
    "PromoRule",
    "BookingInboxService",
    "CardView",
    "CustomerLoyalty",
    "BookingService",
    "CashService",
    "CatalogService",
    "ConsentService",
    "NotificationAdminService",
    "WhatsappService",
    "CrmService",
    "CustomerResolution",
    "CustomerService",
    "DayView",
    "DepositConfirmation",
    "DepositResolutionService",
    "EmployeeService",
    "ExpenseService",
    "InboxDeposit",
    "JobDetail",
    "JobService",
    "ManualBooking",
    "ManualDeposit",
    "OperationService",
    "PaymentInput",
    "QuoteService",
    "Rescheduled",
    "ResultService",
    "RetroPayment",
    "StaffPaymentService",
    "VehicleResolution",
    "VehicleService",
    "WithdrawalService",
    "check_price",
]
