from django.contrib import admin
from django.db import models

from config.forms import ThousandsDecimalField, ThousandsSeparatorInput
from orders.models import (
    CustomDesign,
    CustomDesignImage,
    DeliveryMethod,
    Order,
    OrderItem,
    OrderItemOption,
)
from payments.models import Payment


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    readonly_fields = ("product_name", "unit_price", "surcharge_percent", "total_price")


class CustomDesignInline(admin.TabularInline):
    """The custom-design request itself; its images are managed on the
    CustomDesign admin page (Django does not support nested inlines)."""

    model = CustomDesign
    extra = 0
    max_num = 1
    readonly_fields = ("surcharge_percent", "status", "created_at")


class PaymentInline(admin.StackedInline):
    model = Payment
    extra = 0
    can_delete = False
    readonly_fields = (
        "order",
        "amount",
        "authority",
        "status",
        "needs_reconciliation",
        "result_code",
        "paid_at",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = (
        "order_number",
        "id",
        "customer_phone",
        "customer_full_name",
        "status",
        "delivery_method_name",
        "total_price",
        "created_at",
    )
    list_filter = ("status", "created_at")
    search_fields = ("id", "order_number", "user__phone_number", "user__national_id")
    readonly_fields = (
        "id",
        "order_number",
        "total_price",
        "customer_full_name",
        "shipping_address",
        "shipping_postal_code",
        "delivery_method",
        "delivery_method_code",
        "delivery_method_name",
        "delivery_fee",
        "created_at",
        "updated_at",
    )
    inlines = [OrderItemInline, CustomDesignInline, PaymentInline]

    @admin.display(description="Customer phone", ordering="user__phone_number")
    def customer_phone(self, obj):
        return obj.user.phone_number
    
    @admin.display(description="Customer full name")
    def customer_full_name(self, obj):
        return obj.user.get_full_name() or "-"


@admin.register(DeliveryMethod)
class DeliveryMethodAdmin(admin.ModelAdmin):
    """Configure the checkout delivery choices and their price deltas."""

    list_display = ("name", "code", "price_delta", "is_active", "updated_at")
    list_filter = ("is_active",)
    search_fields = ("name", "code")
    ordering = ("name",)
    # The fee is a Toman amount: show it with grouping (150,000).
    formfield_overrides = {
        models.DecimalField: {
            "form_class": ThousandsDecimalField,
            "widget": ThousandsSeparatorInput,
        },
    }


class CustomDesignImageInline(admin.TabularInline):
    model = CustomDesignImage
    extra = 0


@admin.register(CustomDesign)
class CustomDesignAdmin(admin.ModelAdmin):
    list_display = ("order", "status", "surcharge_percent", "created_at")
    list_filter = ("status", "created_at")
    search_fields = ("order__order_number", "order__user__phone_number")
    readonly_fields = ("order", "surcharge_percent", "created_at")
    inlines = [CustomDesignImageInline]


@admin.register(OrderItemOption)
class OrderItemOptionAdmin(admin.ModelAdmin):
    """Read-only audit view of immutable option snapshots for ordinary staff.

    Purchase-time keys, labels, text values, and deltas must not be edited.
    Superusers may delete them directly or through order deletion.
    """

    list_display = ("item", "attribute_key", "choice_key", "text_value", "price_delta")
    list_filter = ("input_type",)
    search_fields = ("attribute_key", "choice_key", "item__order__order_number")
    list_select_related = ("item", "item__order")
    readonly_fields = tuple(field.name for field in OrderItemOption._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser
