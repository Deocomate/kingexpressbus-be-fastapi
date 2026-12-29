"""Import all models so Alembic / metadata see every table."""

from app.infrastructure.persistence.models.admin_device import AdminDevice
from app.infrastructure.persistence.models.ai_prompt import AiPromptSettings
from app.infrastructure.persistence.models.assistant import (
    AssistantAction,
    AssistantMessage,
    AssistantSession,
    AssistantSettings,
)
from app.infrastructure.persistence.models.booking import Booking
from app.infrastructure.persistence.models.booking_extra_ticket import BookingExtraTicket
from app.infrastructure.persistence.models.fleet import Bus, BusService, bus_bus_service
from app.infrastructure.persistence.models.hotel import Hotel, HotelBooking, HotelRoom
from app.infrastructure.persistence.models.location import (
    District,
    DistrictType,
    Province,
    Stop,
)
from app.infrastructure.persistence.models.mail_queue import (
    BookingMailLog,
    FailedMailJob,
    MailJob,
)
from app.infrastructure.persistence.models.message_template import MessageTemplate
from app.infrastructure.persistence.models.ops import Route, RouteStop, Trip, TripBlock
from app.infrastructure.persistence.models.surcharge import (
    HolidaySurcharge,
    HolidaySurchargeRoute,
    HolidaySurchargeTrip,
)
from app.infrastructure.persistence.models.tour import Tour, TourBooking
from app.infrastructure.persistence.models.user import (
    EmailVerificationToken,
    PasswordResetToken,
    User,
)
from app.infrastructure.persistence.models.website import Menu, WebProfile
from app.infrastructure.persistence.models.whatsapp import (
    WhatsAppAiRun,
    WhatsAppConversation,
    WhatsAppMessage,
    WhatsAppSettings,
)

__all__ = [
    "AdminDevice",
    "AiPromptSettings",
    "AssistantAction",
    "AssistantMessage",
    "AssistantSession",
    "AssistantSettings",
    "Booking",
    "BookingExtraTicket",
    "BookingMailLog",
    "Bus",
    "BusService",
    "District",
    "DistrictType",
    "EmailVerificationToken",
    "FailedMailJob",
    "HolidaySurcharge",
    "HolidaySurchargeRoute",
    "HolidaySurchargeTrip",
    "Hotel",
    "HotelBooking",
    "HotelRoom",
    "MailJob",
    "Menu",
    "MessageTemplate",
    "PasswordResetToken",
    "Province",
    "Route",
    "RouteStop",
    "Stop",
    "Tour",
    "TourBooking",
    "Trip",
    "TripBlock",
    "User",
    "WebProfile",
    "WhatsAppAiRun",
    "WhatsAppConversation",
    "WhatsAppMessage",
    "WhatsAppSettings",
    "bus_bus_service",
]
