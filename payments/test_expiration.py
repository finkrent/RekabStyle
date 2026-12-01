"""Tests for payment-session expiration (`manage.py expire_payments`).

The command must never assume an expired session is unpaid: every attempt with
a gateway track id is verified with Zibal first, and only a confirmed unpaid
attempt is failed (together with its order).
"""
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from orders.models import DeliveryMethod, Order
from payments.management.commands.expire_payments import (
    Command as ExpirePaymentsCommand,
)
from payments.models import Payment
from payments.services.zibal import ZibalError
from payments.tests import (
    INITIATE_URL,
    REQUEST_TARGET,
    SMS_ADMIN_TARGET,
    SMS_CUSTOMER_TARGET,
    VERIFY_TARGET,
    PaymentTestBase,
)


class ExpirationTestBase(PaymentTestBase):
    """PaymentTestBase plus attempts whose window has (or has not) passed."""

    def _attempt(self, *, expired_minutes=10, track_id="12345"):
        """A pending attempt whose session expired N minutes ago.

        A negative ``expired_minutes`` yields a session that is still open.
        """
        payment = self._make_payment(track_id=track_id)
        Payment.objects.filter(pk=payment.pk).update(
            expires_at=timezone.now() - timedelta(minutes=expired_minutes)
        )
        payment.refresh_from_db()
        return payment

    def _run(self, **options):
        """Run the command, returning its (stdout, stderr) text."""
        stdout, stderr = StringIO(), StringIO()
        call_command("expire_payments", stdout=stdout, stderr=stderr, **options)
        return stdout.getvalue(), stderr.getvalue()


class ExpirePaymentsCommandTests(ExpirationTestBase):
    @patch(VERIFY_TARGET)
    def test_confirmed_unpaid_attempt_fails_with_its_order(self, mock_verify):
        mock_verify.return_value = self._verify_result(paid=False, result=202)
        payment = self._attempt()

        stdout, _ = self._run(grace_period_seconds=0)

        payment.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(payment.status, Payment.STATUS_FAILED)
        self.assertEqual(payment.result_code, 202)
        self.assertEqual(self.order.status, Order.STATUS_FAILED)
        mock_verify.assert_called_once_with("12345")
        self.assertIn("1 closed", stdout)

    @patch(VERIFY_TARGET)
    def test_attempt_inside_the_grace_period_is_untouched(self, mock_verify):
        # The default grace period is five minutes; this session lapsed three
        # minutes ago, so it is still treated as live.
        payment = self._attempt(expired_minutes=3)

        self._run()

        payment.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(payment.status, Payment.STATUS_PENDING)
        self.assertEqual(self.order.status, Order.STATUS_PENDING)
        mock_verify.assert_not_called()

    @patch(VERIFY_TARGET)
    def test_attempt_inside_an_open_window_is_untouched(self, mock_verify):
        payment = self._attempt(expired_minutes=-5)

        self._run(grace_period_seconds=0)

        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.STATUS_PENDING)
        mock_verify.assert_not_called()

    @patch(SMS_ADMIN_TARGET)
    @patch(SMS_CUSTOMER_TARGET)
    @patch(VERIFY_TARGET)
    def test_attempt_paid_at_the_last_moment_is_recovered(
        self, mock_verify, mock_customer_sms, mock_admin_sms
    ):
        mock_verify.return_value = self._verify_result(
            amount=int(self.order.total_price) * 10
        )
        payment = self._attempt()

        stdout, _ = self._run(grace_period_seconds=0)

        payment.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(payment.status, Payment.STATUS_SUCCESS)
        self.assertIsNotNone(payment.paid_at)
        self.assertEqual(self.order.status, Order.STATUS_PAID)
        mock_customer_sms.assert_called_once()
        self.assertIn("recovered", stdout)

    @patch(VERIFY_TARGET, side_effect=ZibalError("gateway down"))
    def test_unreachable_gateway_leaves_the_attempt_pending(self, mock_verify):
        payment = self._attempt()

        _, stderr = self._run(grace_period_seconds=0)

        payment.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(payment.status, Payment.STATUS_PENDING)
        self.assertEqual(self.order.status, Order.STATUS_PENDING)
        self.assertIn("unreachable", stderr)

    @patch(VERIFY_TARGET)
    def test_dry_run_reports_without_changing_anything(self, mock_verify):
        payment = self._attempt()

        stdout, _ = self._run(grace_period_seconds=0, dry_run=True)

        payment.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(payment.status, Payment.STATUS_PENDING)
        self.assertEqual(self.order.status, Order.STATUS_PENDING)
        self.assertIn("dry run", stdout)
        mock_verify.assert_not_called()

    @patch(VERIFY_TARGET)
    def test_attempt_without_a_gateway_track_id_is_closed(self, mock_verify):
        # The initiation never received a track id, so there is nothing at
        # Zibal to verify; the attempt is closed without a gateway call.
        payment = self._attempt(track_id="")

        self._run(grace_period_seconds=0)

        payment.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(payment.status, Payment.STATUS_FAILED)
        self.assertEqual(self.order.status, Order.STATUS_FAILED)
        mock_verify.assert_not_called()

    @patch(VERIFY_TARGET)
    def test_attempt_awaiting_reconciliation_is_left_to_staff(self, mock_verify):
        payment = self._attempt()
        Payment.objects.filter(pk=payment.pk).update(needs_reconciliation=True)

        self._run(grace_period_seconds=0)

        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.STATUS_PENDING)
        mock_verify.assert_not_called()

    def test_a_flagged_attempt_is_never_failed_under_the_lock(self):
        # The candidate query excludes flagged rows; a flag set concurrently
        # (by a late callback) must also win inside the row lock.
        payment = self._attempt()
        Payment.objects.filter(pk=payment.pk).update(needs_reconciliation=True)

        closed = ExpirePaymentsCommand._fail_attempt_and_order(payment)

        payment.refresh_from_db()
        self.assertFalse(closed)
        self.assertEqual(payment.status, Payment.STATUS_PENDING)

    @patch(VERIFY_TARGET)
    def test_close_on_a_gateway_error_is_reported_as_ambiguous(self, mock_verify):
        # Result 103 means "merchant is inactive": a gateway refusal, not proof
        # that the session was never paid, so the log must say so.
        mock_verify.return_value = self._verify_result(paid=False, result=103)
        payment = self._attempt()

        stdout, stderr = self._run(grace_period_seconds=0)

        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.STATUS_FAILED)
        self.assertIn("instead of 202", stderr)
        self.assertNotIn("instead of 202", stdout)


class ExpiredOrderLockTests(ExpirationTestBase):
    @patch(VERIFY_TARGET)
    def test_closed_order_cannot_be_edited_or_paid_again(self, mock_verify):
        mock_verify.return_value = self._verify_result(paid=False, result=202)
        self._attempt()
        self._run(grace_period_seconds=0)
        self.client.force_login(self.user)

        patch_response = self.client.patch(
            reverse("order-detail", args=[self.order.pk]),
            {"items": [{"product_id": self.product.pk, "quantity": 1}]},
            content_type="application/json",
        )
        self.assertEqual(patch_response.status_code, 400)

        initiate_response = self.client.post(
            INITIATE_URL, self._initiate_payload(), content_type="application/json"
        )
        self.assertEqual(initiate_response.status_code, 400)


class PaymentWindowTests(ExpirationTestBase):
    @patch(REQUEST_TARGET, return_value="98765")
    def test_initiation_records_the_expiration(self, mock_request):
        self.client.force_login(self.user)
        before = timezone.now()

        response = self.client.post(
            INITIATE_URL, self._initiate_payload(), content_type="application/json"
        )

        lifetime = timedelta(seconds=settings.PAYMENT_PENDING_TIMEOUT_SECONDS)
        self.assertEqual(response.status_code, 201)
        payment = Payment.objects.get(authority="98765")
        self.assertGreaterEqual(payment.expires_at, before + lifetime)
        self.assertLessEqual(payment.expires_at, timezone.now() + lifetime)

    @patch(REQUEST_TARGET)
    def test_resuming_an_attempt_keeps_its_expiration(self, mock_request):
        payment = self._make_payment(track_id="12345")
        original = timezone.now() + timedelta(minutes=5)
        Payment.objects.filter(pk=payment.pk).update(expires_at=original)
        self.client.force_login(self.user)

        response = self.client.post(
            INITIATE_URL, self._initiate_payload(), content_type="application/json"
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["resumed"])
        payment.refresh_from_db()
        self.assertEqual(payment.expires_at, original)
        mock_request.assert_not_called()

    def test_order_list_reports_the_payment_window(self):
        payment = self._attempt()
        self.client.force_login(self.user)

        response = self.client.get(reverse("order-list"))

        summary = response.data["results"][0]
        self.assertEqual(summary["payment_status"], Payment.STATUS_PENDING)
        self.assertIsNotNone(summary["payment_expires_at"])

    @patch(REQUEST_TARGET)
    def test_resume_is_allowed_when_the_locked_method_went_inactive(
        self, mock_request
    ):
        # The order's snapshot keeps the code; staff may deactivate the method
        # afterwards, and the customer must still be able to resume.
        self._make_payment(track_id="12345")
        DeliveryMethod.objects.filter(pk=self.delivery_method.pk).update(
            is_active=False
        )
        self.client.force_login(self.user)

        response = self.client.post(
            INITIATE_URL, self._initiate_payload(), content_type="application/json"
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["resumed"])
        mock_request.assert_not_called()

    @patch(REQUEST_TARGET)
    def test_inactive_method_still_blocks_a_new_session(self, mock_request):
        DeliveryMethod.objects.filter(pk=self.delivery_method.pk).update(
            is_active=False
        )
        self.client.force_login(self.user)

        response = self.client.post(
            INITIATE_URL, self._initiate_payload(), content_type="application/json"
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("not available", response.data["detail"])
        mock_request.assert_not_called()
        self.assertFalse(Payment.objects.filter(order=self.order).exists())
