import secrets
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone

from products.models import Product


class DeliveryMethod(models.Model):
    """A delivery option offered at checkout, with its price delta.

    Staff manage these in Django Admin. Orders snapshot the chosen method's
    code, name, and fee, so renaming, repricing, or deactivating a method never
    rewrites historical orders.
    """

    code = models.SlugField("Code", max_length=32, unique=True)
    name = models.CharField("Name", max_length=100)
    price_delta = models.DecimalField(
        "Price delta (Toman)",
        max_digits=12,
        decimal_places=0,
        default=0,
        validators=[MinValueValidator(0)],
    )
    is_active = models.BooleanField("Active", default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("name",)
        verbose_name = "delivery method"
        verbose_name_plural = "delivery methods"

    def __str__(self):
        return f"{self.name} ({self.price_delta} Toman)"


class Order(models.Model):
    STATUS_PENDING = "pending"
    STATUS_PAID = "paid"
    STATUS_FAILED = "failed"
    STATUS_PROCESSING = "processing"
    STATUS_SHIPPED = "shipped"
    STATUS_DELIVERED = "delivered"
    STATUS_CANCELLED = "cancelled"

    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_PAID, "Paid"),
        (STATUS_FAILED, "Failed"),
        (STATUS_PROCESSING, "Processing"),
        (STATUS_SHIPPED, "Shipped"),
        (STATUS_DELIVERED, "Delivered"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    order_number = models.CharField(
        "Order number", max_length=20, unique=True, editable=False
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="orders"
    )
    status = models.CharField(
        "Status", max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True
    )
    total_price = models.DecimalField(
        "Total price (Toman)", max_digits=14, decimal_places=0, default=0
    )
    shipping_address = models.TextField("Shipping address", blank=True)
    shipping_postal_code = models.CharField("Shipping postal code", max_length=10, blank=True)
    delivery_method = models.ForeignKey(
        DeliveryMethod,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="orders",
        verbose_name="Delivery method",
    )
    # Purchase-time snapshot: totals and displays never depend on the current
    # DeliveryMethod row, which staff may rename or reprice later.
    delivery_method_code = models.CharField(
        "Delivery method code", max_length=32, blank=True
    )
    delivery_method_name = models.CharField(
        "Delivery method name", max_length=100, blank=True
    )
    delivery_fee = models.DecimalField(
        "Delivery fee (Toman)", max_digits=12, decimal_places=0, default=0
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-created_at",)

    def __str__(self):
        return self.order_number

    def save(self, *args, **kwargs):
        if not self.order_number:
            self.order_number = self.generate_order_number()
        super().save(*args, **kwargs)

    @staticmethod
    def generate_order_number():
        return f"{timezone.now():%Y-%m-%d}-{secrets.token_hex(4).upper()}"


class OrderItem(models.Model):
    """A line item that preserves the product name and price at purchase time.

    ``surcharge_percent`` freezes the custom-design surcharge that applied to
    this line at purchase time (0 for regular items), so the snapshot stays
    correct even if the global surcharge setting changes later.
    """

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    # SET_NULL (not PROTECT) so a product can be removed from the catalog even
    # after it was ordered. The line is self-contained: product_name and the
    # prices below are snapshotted at checkout, so deleting the Product only
    # nulls this pointer and never changes what the order shows or totals.
    product = models.ForeignKey(
        Product,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="order_items",
    )
    product_name = models.CharField("Product name", max_length=200)
    unit_price = models.DecimalField("Unit price (Toman)", max_digits=12, decimal_places=0)
    quantity = models.PositiveIntegerField("Quantity", default=1)
    surcharge_percent = models.DecimalField(
        "Custom-design surcharge %", max_digits=5, decimal_places=2, default=Decimal("0")
    )
    total_price = models.DecimalField("Total price (Toman)", max_digits=14, decimal_places=0)

    class Meta:
        ordering = ("id",)

    def __str__(self):
        return f"{self.product_name} x{self.quantity}"

    def save(self, *args, **kwargs):
        self.total_price = self.unit_price * self.quantity
        super().save(*args, **kwargs)


def design_image_path(instance, filename):
    """Random storage path under designs/YYYY/MM/.

    The user-supplied filename and directory structure never reach the disk;
    only the extension is kept (the extension itself is decided server-side
    by the re-encoding step, never trusted from the client).
    """
    extension = Path(filename).suffix.lower() or ".png"
    return f"designs/{timezone.now():%Y/%m}/{uuid4().hex}{extension}"


class CustomDesign(models.Model):
    """A customer's custom-design request attached to an order.

    Created at checkout through POST /api/v1/orders/ (the customer checks
    "Custom Design" on the order page, picks some of his order items, and
    supplies a description + 1-3 images). Selected line items are priced at
    the product price plus ``surcharge_percent`` (30% by default) and the
    images + description are stored here so staff know what to produce.

    ``status`` exists for the future designer-review workflow (Pending ->
    In Review -> Approved/Rejected -> Completed); nothing sets it yet besides
    the default.
    """

    STATUS_PENDING = "pending"
    STATUS_IN_REVIEW = "in_review"
    STATUS_APPROVED = "approved"
    STATUS_REJECTED = "rejected"
    STATUS_COMPLETED = "completed"

    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_IN_REVIEW, "In Review"),
        (STATUS_APPROVED, "Approved"),
        (STATUS_REJECTED, "Rejected"),
        (STATUS_COMPLETED, "Completed"),
    ]

    order = models.OneToOneField(
        Order, on_delete=models.CASCADE, related_name="custom_design"
    )
    order_items = models.ManyToManyField(
        OrderItem,
        related_name="custom_designs",
        verbose_name="Customized order items",
        help_text="The order items this design applies to (each carries the surcharge).",
    )
    description = models.TextField("Description")
    surcharge_percent = models.DecimalField(
        "Surcharge %", max_digits=5, decimal_places=2, default=Decimal("30")
    )
    status = models.CharField(
        "Status", max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Custom design for {self.order.order_number}"


class CustomDesignImage(models.Model):
    """One uploaded design image (1-3 per custom-design order)."""

    design = models.ForeignKey(
        CustomDesign, on_delete=models.CASCADE, related_name="images"
    )
    image = models.ImageField("Image", upload_to=design_image_path)
    position = models.PositiveSmallIntegerField("Position", default=0)

    class Meta:
        ordering = ("position", "id")

    def __str__(self):
        return f"Image #{self.position} of {self.design}"


class OrderItemOption(models.Model):
    """Immutable snapshot of one selected product option on an order item.

    Keys, labels, the text value, and the applied price delta are copied at
    purchase time so historical orders stay correct after administrators
    edit or deactivate the current attribute/choice definitions. The FK
    references use SET_NULL to preserve history even if a definition row
    is deleted.
    """

    item = models.ForeignKey(OrderItem, on_delete=models.CASCADE, related_name="options")
    attribute = models.ForeignKey(
        "products.ProductAttribute",
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
        verbose_name="Attribute",
    )
    attribute_key = models.CharField("Attribute key", max_length=64)
    attribute_label = models.CharField("Attribute label", max_length=120)
    input_type = models.CharField("Input type", max_length=10)
    choice = models.ForeignKey(
        "products.AttributeChoice",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Choice",
    )
    choice_key = models.CharField("Choice key", max_length=64, blank=True)
    choice_label = models.CharField("Choice label", max_length=120, blank=True)
    text_value = models.TextField("Text value", blank=True, default="")
    price_delta = models.DecimalField(
        "Applied price delta (Toman)", max_digits=12, decimal_places=0, default=0
    )

    class Meta:
        ordering = ("id",)

    def __str__(self):
        return f"{self.attribute_key}: {self.choice_key or self.text_value}"
