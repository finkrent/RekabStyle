"""Close payment sessions whose lifetime has passed, after checking Zibal.

Initiating a payment snapshots the delivery method onto the order and locks it:
items, options, and the delivery method cannot change while the attempt is
pending. ``Payment.expires_at`` bounds that window.

This command closes the attempts whose window has passed (plus the configured
grace period). It never assumes the outcome: every attempt with a gateway
session is verified with Zibal first, so a customer who paid at the last moment
is still recorded as paid. Only a confirmed unpaid session is failed, and that
also fails its pending order - the customer then places a new order instead of
editing the locked one. Attempts flagged for reconciliation are left to staff
and are not re-verified here. A close that rested on any other gateway answer
(a refusal such as "merchant inactive", not result 202) is reported as
ambiguous, because only 202 proves the session was never paid.

Schedule it from cron (or a systemd timer), for example every five minutes:

    */5 * * * * cd /srv/mimo_2.5 && .venv/bin/python manage.py expire_payments
"""
import logging
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from orders.models import Order
from payments.models import Payment
from payments.services.payments import PaymentError, verify_and_complete_payment
from payments.services.zibal import CONFIRMED_UNPAID_RESULT_CODE, ZibalError

logger = logging.getLogger(__name__)

# Outcome keys; each one also has a human-readable summary line.
EXPIRED = "expired"
RECOVERED = "recovered"
DEFERRED = "deferred"
SKIPPED = "skipped"
DRY_RUN = "dry_run"

OUTCOME_LABELS = {
    EXPIRED: "closed after Zibal confirmed the session was not paid",
    RECOVERED: "recovered: Zibal confirmed the payment, the order is paid",
    DEFERRED: "left pending: Zibal was unreachable, retried on the next run",
    SKIPPED: "skipped: already settled elsewhere",
    DRY_RUN: "would be verified and closed",
}


class Command(BaseCommand):
    help = (
        "Verify and close pending payment attempts whose expiration (plus the "
        "grace period) has passed. Unpaid attempts fail with their order."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="List the attempts that would be processed without changing anything.",
        )
        parser.add_argument(
            "--grace-period-seconds",
            type=int,
            default=None,
            help=(
                "Seconds to wait past expires_at before closing an attempt. "
                "Defaults to PAYMENT_EXPIRATION_GRACE_PERIOD_SECONDS."
            ),
        )

    def handle(self, *args, **options):
        self.dry_run = options["dry_run"]
        cutoff = timezone.now() - self._grace_period(
            options["grace_period_seconds"]
        )

        expired_attempts = (
            Payment.objects.filter(
                status=Payment.STATUS_PENDING,
                # Reconciliation rows represent captured money; staff resolve
                # them, so automation must neither fail nor re-verify them.
                needs_reconciliation=False,
                expires_at__isnull=False,
                expires_at__lt=cutoff,
            )
            .select_related("order")
            .order_by("expires_at")
        )

        outcomes = {}
        for payment in expired_attempts.iterator(chunk_size=200):
            outcome = self._process(payment)
            outcomes[outcome] = outcomes.get(outcome, 0) + 1
        self._write_summary(outcomes)

    # --- per-attempt handling -------------------------------------------

    def _process(self, payment):
        """Settle one expired attempt and return its outcome key."""
        label = f"payment #{payment.pk} (order {payment.order.order_number})"
        if self.dry_run:
            self.stdout.write(f"[dry run] {label}: {OUTCOME_LABELS[DRY_RUN]}")
            return DRY_RUN

        if not self._has_gateway_session(payment):
            # Nothing exists at Zibal to ask about: the initiation never got a
            # track id (a crashed request), or the stored one is not a Zibal
            # track id. Both are unverifiable, so they are simply closed.
            if not self._fail_attempt_and_order(payment):
                return self._skip(label, "already settled")
            logger.warning(
                "Closed payment %s without verification: no usable Zibal track "
                "id (%r).",
                payment.pk,
                payment.authority,
            )
            self.stdout.write(f"{label}: closed, no verifiable gateway session.")
            return EXPIRED

        try:
            verify_and_complete_payment(payment.authority)
        except ZibalError as exc:
            logger.warning("Could not verify payment %s: %s", payment.pk, exc)
            self.stderr.write(f"{label}: left pending, Zibal is unreachable ({exc}).")
            return DEFERRED
        except PaymentError as exc:
            # Zibal answered: this session was not paid. The service already
            # failed the attempt and a pending order; a settled order keeps its
            # status, so only a surviving attempt is closed here.
            payment.refresh_from_db()
            if (
                payment.status == Payment.STATUS_PENDING
                and not payment.needs_reconciliation
            ):
                self._fail_attempt_and_order(payment)
                payment.refresh_from_db()
            self._warn_if_the_answer_is_ambiguous(label, payment)
            return self._report_closed(label, payment, detail=str(exc))

        payment.refresh_from_db()
        if payment.status == Payment.STATUS_SUCCESS:
            logger.info(
                "Payment %s for order %s was paid; recovered after expiration.",
                payment.pk,
                payment.order.order_number,
            )
            self.stdout.write(f"{label}: {OUTCOME_LABELS[RECOVERED]}.")
            return RECOVERED
        return self._report_closed(label, payment, detail="settled by verify")

    def _report_closed(self, label, payment, detail):
        """Report the attempt's post-verification state as an outcome key."""
        if payment.status == Payment.STATUS_PENDING:
            return self._skip(label, "still pending after verification")
        if payment.needs_reconciliation:
            logger.error("Payment %s needs reconciliation (%s).", payment.pk, detail)
            self.stderr.write(
                self.style.WARNING(
                    f"{label}: {OUTCOME_LABELS[EXPIRED]}, but staff must "
                    "reconcile it."
                )
            )
        else:
            logger.info("Expired payment %s: %s", payment.pk, detail)
            self.stdout.write(f"{label}: {OUTCOME_LABELS[EXPIRED]}.")
        return EXPIRED

    def _skip(self, label, reason):
        logger.info("Skipped %s: %s", label, reason)
        self.stdout.write(f"{label}: {OUTCOME_LABELS[SKIPPED]} ({reason}).")
        return SKIPPED

    def _warn_if_the_answer_is_ambiguous(self, label, payment):
        """Flag a close that rested on a gateway error instead of result 202.

        Result 202 proves the customer never paid; every other result code is a
        gateway refusal ("merchant inactive", ...), so a close based on it is
        reported for staff review rather than treated as a settled session.
        """
        if payment.status == Payment.STATUS_PENDING or payment.needs_reconciliation:
            return
        if payment.result_code == CONFIRMED_UNPAID_RESULT_CODE:
            return
        logger.warning(
            "Payment %s was closed on Zibal result %s, which does not confirm "
            "an unpaid session.",
            payment.pk,
            payment.result_code,
        )
        self.stderr.write(
            self.style.WARNING(
                f"{label}: closed, but Zibal returned {payment.result_code} "
                "instead of 202; no unpaid session was confirmed."
            )
        )

    # --- helpers --------------------------------------------------------

    @staticmethod
    def _grace_period(seconds):
        if seconds is None:
            seconds = settings.PAYMENT_EXPIRATION_GRACE_PERIOD_SECONDS
        if seconds < 0:
            raise CommandError("The grace period cannot be negative.")
        return timedelta(seconds=seconds)

    @staticmethod
    def _has_gateway_session(payment):
        """Whether a Zibal track id exists that verification could query."""
        return bool(payment.authority) and str(payment.authority).isdigit()

    @staticmethod
    def _fail_attempt_and_order(payment):
        """Fail the attempt, and its order while the order is still pending.

        Returns False when the attempt was already settled - or flagged for
        reconciliation - by someone else, so a concurrent callback or a second
        cron run stays harmless.
        """
        with transaction.atomic():
            attempt = Payment.objects.select_for_update().get(pk=payment.pk)
            if (
                attempt.status != Payment.STATUS_PENDING
                or attempt.needs_reconciliation
            ):
                return False
            attempt.status = Payment.STATUS_FAILED
            attempt.save(update_fields=["status", "updated_at"])
            order = Order.objects.select_for_update().get(pk=attempt.order_id)
            if order.status == Order.STATUS_PENDING:
                order.status = Order.STATUS_FAILED
                order.save(update_fields=["status", "updated_at"])
        return True

    def _write_summary(self, outcomes):
        total = sum(outcomes.values())
        if not total:
            self.stdout.write(self.style.SUCCESS("No expired payment attempts."))
            return
        self.stdout.write(
            self.style.SUCCESS(f"Processed {total} expired payment attempt(s).")
        )
        for outcome, count in sorted(outcomes.items()):
            self.stdout.write(f"  {count} {OUTCOME_LABELS[outcome]}")
