"""Payment attempts and their expiration.

A Zibal session locks its order: no item, option, or delivery-method changes
while an attempt is pending. ``expires_at`` ends that window; once it has
passed (plus the configured grace period) the ``expire_payments`` command
verifies the attempt with Zibal and only then closes it, so a customer who
paid at the last moment is never lost.
"""
from django.conf import settings
from django.db import models


class Payment(models.Model):
    """A Zibal payment attempt for an order."""

    STATUS_PENDING = "pending"
    STATUS_SUCCESS = "success"
    STATUS_FAILED = "failed"

    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_SUCCESS, "Success"),
        (STATUS_FAILED, "Failed"),
    ]

    order = models.ForeignKey(
        "orders.Order", on_delete=models.PROTECT, related_name="payments"
    )
    amount = models.DecimalField("Amount (Toman)", max_digits=14, decimal_places=0)
    authority = models.CharField("Zibal track ID", max_length=64, blank=True, db_index=True)
    status = models.CharField(
        "Status", max_length=10, choices=STATUS_CHOICES, default=STATUS_PENDING
    )
    # Set only when another successful attempt already paid the same order.
    # It retains visibility for staff reconciliation/refund workflows.
    needs_reconciliation = models.BooleanField(default=False)
    result_code = models.IntegerField("Gateway result code", null=True, blank=True)
    paid_at = models.DateTimeField("Paid at", null=True, blank=True)
    # When the pending session stops locking the order. Attempts created
    # before this column existed are backfilled by migration 0003, so the
    # expiration command can rely on it for every pending attempt.
    expires_at = models.DateTimeField(
        "Expires at", null=True, blank=True, db_index=True
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-created_at",)

    def __str__(self):
        return f"Payment #{self.pk} for order {self.order.order_number} ({self.status})"
