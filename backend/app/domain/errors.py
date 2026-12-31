"""Catálogo cerrado de códigos de error de la API — ADR-0013."""

from enum import StrEnum


class ErrorCode(StrEnum):
    DUPLICATE_IDEMPOTENT = "DUPLICATE_IDEMPOTENT"
    NOT_FOUND = "NOT_FOUND"
    UNAUTHENTICATED = "UNAUTHENTICATED"
    FORBIDDEN = "FORBIDDEN"
    ORIGIN_NOT_ALLOWED = "ORIGIN_NOT_ALLOWED"
    INVALID_CREDENTIALS = "INVALID_CREDENTIALS"
    EMAIL_TAKEN = "EMAIL_TAKEN"
    USERNAME_TAKEN = "USERNAME_TAKEN"
    NAME_TAKEN = "NAME_TAKEN"
    PROFILE_IN_USE = "PROFILE_IN_USE"
    CODE_TAKEN = "CODE_TAKEN"
    IN_USE = "IN_USE"
    SLUG_TAKEN = "SLUG_TAKEN"
    SLUG_RESERVED = "SLUG_RESERVED"
    PASSWORD_CHANGE_REQUIRED = "PASSWORD_CHANGE_REQUIRED"
    INVALID_IMAGE = "INVALID_IMAGE"
    IMAGE_TOO_SMALL = "IMAGE_TOO_SMALL"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    STORAGE_UNAVAILABLE = "STORAGE_UNAVAILABLE"
    #: Avisos por WhatsApp (7C.4): sin configurar o Meta no contesta; Meta rechazó el pedido;
    #: el número ya está conectado en otro negocio.
    WHATSAPP_UNAVAILABLE = "WHATSAPP_UNAVAILABLE"
    WHATSAPP_REJECTED = "WHATSAPP_REJECTED"
    WHATSAPP_NUMBER_TAKEN = "WHATSAPP_NUMBER_TAKEN"
    ONBOARDING_INCOMPLETE = "ONBOARDING_INCOMPLETE"
    CONFLICT = "CONFLICT"
    # Turnero público (FASE-5-CONTRATO §4.2, PR 5.2).
    TOO_MANY_ACTIVE_BOOKINGS = "TOO_MANY_ACTIVE_BOOKINGS"
    SERVICE_NOT_BOOKABLE = "SERVICE_NOT_BOOKABLE"
    INVALID_PHONE = "INVALID_PHONE"
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"
    #: El `EXCLUDE` de `bookings` rechazó el horario (FASE-5-CONTRATO Z5).
    SLOT_TAKEN = "SLOT_TAKEN"
    #: Un bloqueo de agenda pisa el horario pedido (D5-10: el dueño no se sale de un bloqueo).
    BLOCKED = "BLOCKED"
    #: La acción no está permitida desde el estado actual del job (FASE-6-CONTRATO §3.2, A3).
    INVALID_TRANSITION = "INVALID_TRANSITION"
    #: Otro cliente vivo ya tiene ese teléfono / otro vehículo vivo ya tiene esa patente
    #: (FASE-7-CONTRATO §3.3): no se fusionan, se corrige a mano (D7-6).
    PHONE_TAKEN = "PHONE_TAKEN"
    PLATE_TAKEN = "PLATE_TAKEN"
    #: Ya hay un cierre de caja vivo de ese medio y ese día (FASE-7-CONTRATO §3.2, M11).
    CLOSING_EXISTS = "CLOSING_EXISTS"
    #: El medio de pago no está habilitado para egresos (`for_expense = false`) — FASE-7B §5.
    PAYMENT_METHOD_NOT_FOR_EXPENSE = "PAYMENT_METHOD_NOT_FOR_EXPENSE"
    TIP_POOL_EXCEEDED = "TIP_POOL_EXCEEDED"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    RATE_LIMITED = "RATE_LIMITED"
    INTERNAL_ERROR = "INTERNAL_ERROR"
