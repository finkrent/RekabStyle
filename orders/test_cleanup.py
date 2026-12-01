"""Tests for order retention (`manage.py cleanup_orders`).

The command may only forget an order that cannot represent money. Any attempt
that is pending, flagged for reconciliation, recorded as paid, successful, or
closed on an ambiguous gateway answer keeps its order and payment history.
"""
import tempfile
from datetime import timedelta
from io import StringIO
from pathlib import Path

from django.core.files.base import ContentFile
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone

from orders.models import CustomDesign, CustomDesignImage, Order
from payments.models import Payment

from .tests import OrderTestBase


class CleanupOrdersCommandTests(OrderTestBase):
    def setUp(self):
        super().setUp()
        self.user, self.address = self._make_complete_user()

    # --- helpers ---------------------------------------------------------

    def _age_order(self, order, *, days=0, hours=0, updated_hours=None):
        """Age the order's clocks; ``updated_hours`` ages only last activity."""
        now = timezone.now()
        created = now - timedelta(days=days, hours=hours)
        updated = (
            created if updated_hours is None else now - timedelta(hours=updated_hours)
        )
        Order.objects.filter(pk=order.pk).update(
            created_at=created, updated_at=updated
        )
        order.refresh_from_db()
        return order

    def _order(self, *, status=Order.STATUS_PENDING, days=0, hours=0, updated_hours=None):
        order = self._age_order(
            self._create_order(self.user, self.address),
            days=days,
            hours=hours,
            updated_hours=updated_hours,
        )
        if status != Order.STATUS_PENDING:
            # update_fields skips the auto_now column, so the aged clock stays.
            order.status = status
            order.save(update_fields=["status"])
        return order

    def _failed_order(self, **age):
        return self._order(status=Order.STATUS_FAILED, **age)

    @staticmethod
    def _payment(order, **fields):
        return Payment.objects.create(
            order=order, amount=order.total_price, **fields
        )

    def _run(self, **options):
        stdout = StringIO()
        call_command("cleanup_orders", stdout=stdout, **options)
        return stdout.getvalue()

    # --- pending carts ---------------------------------------------------

    def test_deletes_expired_uninitiated_cart(self):
        stale = self._order(hours=25)
        recent = self._order()

        self._run()

        self.assertFalse(Order.objects.filter(pk=stale.pk).exists())
        self.assertTrue(Order.objects.filter(pk=recent.pk).exists())

    def test_keeps_cart_that_was_edited_recently(self):
        # Retention follows last activity, so an old cart a customer is still
        # editing survives.
        cart = self._order(hours=25, updated_hours=1)

        self._run()

        self.assertTrue(Order.objects.filter(pk=cart.pk).exists())

    def test_keeps_cart_with_a_live_attempt(self):
        cart = self._order(hours=25)
        payment = self._payment(
            cart, authority="12345", expires_at=timezone.now() + timedelta(minutes=5)
        )

        stdout = self._run()

        self.assertTrue(Order.objects.filter(pk=cart.pk).exists())
        self.assertTrue(Payment.objects.filter(pk=payment.pk).exists())
        self.assertIn("kept", stdout)

    def test_deletes_cart_whose_attempts_are_all_proven_unpaid(self):
        # The initiation crashed before Zibal issued a track id: no session can
        # exist, so the abandoned cart and its attempt are safe to forget.
        cart = self._order(hours=25)
        self._payment(cart, status=Payment.STATUS_FAILED)

        self._run()

        self.assertFalse(Order.objects.filter(pk=cart.pk).exists())
        self.assertFalse(Payment.objects.filter(order_id=cart.pk).exists())

    # --- failed orders ---------------------------------------------------

    def test_deletes_failed_order_with_confirmed_unpaid_attempt(self):
        order = self._failed_order(days=31)
        payment = self._payment(
            order,
            status=Payment.STATUS_FAILED,
            authority="12345",
            result_code=202,
        )

        self._run()

        self.assertFalse(Order.objects.filter(pk=order.pk).exists())
        self.assertFalse(Payment.objects.filter(pk=payment.pk).exists())

    def test_keeps_failed_order_flagged_for_reconciliation(self):
        # An additional charge, or a verified amount mismatch: the gateway
        # captured money that staff must reconcile or refund.
        order = self._failed_order(days=31)
        payment = self._payment(
            order,
            status=Payment.STATUS_FAILED,
            authority="12345",
            result_code=100,
            needs_reconciliation=True,
            paid_at=timezone.now(),
        )

        stdout = self._run()

        self.assertTrue(Order.objects.filter(pk=order.pk).exists())
        self.assertTrue(Payment.objects.filter(pk=payment.pk).exists())
        self.assertIn("kept", stdout)

    def test_keeps_failed_order_with_a_pending_attempt(self):
        # Zibal stayed unreachable, so the attempt never left `pending` and
        # staff closed the order by hand; a later confirmation must still reach
        # the attempt row.
        order = self._failed_order(days=31)
        payment = self._payment(
            order, authority="12345", expires_at=timezone.now() - timedelta(days=40)
        )

        self._run()

        self.assertTrue(Order.objects.filter(pk=order.pk).exists())
        self.assertTrue(Payment.objects.filter(pk=payment.pk).exists())

    def test_keeps_failed_order_with_an_ambiguous_gateway_answer(self):
        # Result 103 means "merchant is inactive", not "the customer never
        # paid", so the attempt is not proof that no money was involved.
        order = self._failed_order(days=31)
        self._payment(
            order,
            status=Payment.STATUS_FAILED,
            authority="12345",
            result_code=103,
        )

        self._run()

        self.assertTrue(Order.objects.filter(pk=order.pk).exists())

    def test_keeps_failed_order_with_a_successful_payment(self):
        # Staff can close an order by hand; the captured payment still rules.
        order = self._failed_order(days=31)
        payment = self._payment(
            order,
            status=Payment.STATUS_SUCCESS,
            authority="12345",
            result_code=100,
            paid_at=timezone.now(),
        )

        self._run()

        self.assertTrue(Order.objects.filter(pk=order.pk).exists())
        self.assertTrue(Payment.objects.filter(pk=payment.pk).exists())

    def test_keeps_failed_order_with_a_custom_design_in_progress(self):
        order = self._failed_order(days=31)
        design = CustomDesign.objects.create(order=order, description="Old design")
        CustomDesign.objects.filter(pk=design.pk).update(
            status=CustomDesign.STATUS_APPROVED
        )

        stdout = self._run()

        self.assertTrue(Order.objects.filter(pk=order.pk).exists())
        self.assertIn("design", stdout)

    def test_cleanup_deletes_custom_design_files(self):
        with tempfile.TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                order = self._failed_order(days=31)
                design = CustomDesign.objects.create(
                    order=order, description="Old design"
                )
                image = CustomDesignImage.objects.create(design=design, position=0)
                image.image.save("old-design.png", ContentFile(b"image bytes"))
                image_path = Path(media_root, image.image.name)
                self.assertTrue(image_path.exists())

                self._run()

                self.assertFalse(image_path.exists())
                self.assertFalse(Order.objects.filter(pk=order.pk).exists())

    # --- reporting -------------------------------------------------------

    def test_dry_run_reports_without_deleting(self):
        cart = self._order(hours=25)
        order = self._failed_order(days=31)
        kept = self._failed_order(days=31)
        self._payment(
            kept,
            status=Payment.STATUS_FAILED,
            authority="12345",
            result_code=100,
            needs_reconciliation=True,
        )

        stdout = self._run(dry_run=True)

        surviving = Order.objects.filter(pk__in=[cart.pk, order.pk, kept.pk])
        self.assertEqual(surviving.count(), 3)
        self.assertTrue(Payment.objects.filter(order_id=kept.pk).exists())
        self.assertIn("[dry run]", stdout)
        self.assertIn("kept", stdout)

