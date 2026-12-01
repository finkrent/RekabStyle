"""Delete abandoned carts and failed orders that never captured money.

Retention is decided per payment attempt, never per order status alone: an
attempt is *proven unpaid* only when it is failed, carries no reconciliation
flag and no recorded ``paid_at``, and the gateway either never saw it (no
numeric Zibal track id) or its last answer was ``202`` ("Order not paid or
failed"). Every other attempt - pending, flagged for reconciliation, recorded
as paid, successful, or closed on any other gateway answer - can still
represent captured money or pending staff work, so its order and payment
history are kept indefinitely and staff resolve them in Django Admin.

Eligible orders are idle ``pending`` carts (nothing was ever paid) and idle
``failed`` orders (the attempts were confirmed unpaid). Paid, cancelled,
processing, shipped, and delivered orders are never touched, and an order whose
custom design moved past ``pending`` stays because it is designer work in
progress. ``--dry-run`` lists the decisions without changing anything.

Schedule it from cron once per day, for example:

    0 3 * * * cd /srv/mimo_2.5 && .venv/bin/python manage.py cleanup_orders
"""
import logging
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from orders.models import CustomDesign, CustomDesignImage, Order
from payments.models import Payment
from payments.services.zibal import CONFIRMED_UNPAID_RESULT_CODE

logger = logging.getLogger(__name__)

# Outcome keys; each one also has a human-readable summary line.
DELETED = "deleted"
DRY_RUN = "dry_run"
KEPT_EVIDENCE = "kept_evidence"
KEPT_DESIGN = "kept_design"
SKIPPED = "skipped"

OUTCOME_LABELS = {
    DELETED: "deleted",
    DRY_RUN: "would be deleted",
    KEPT_EVIDENCE: "kept: a payment attempt may represent money or staff work",
    KEPT_DESIGN: "kept: a custom design is past the pending stage",
    SKIPPED: "skipped: changed or removed since the candidates were listed",
}


class Command(BaseCommand):
    help = (
        "Delete abandoned pending carts and failed orders whose payment "
        "attempts are all proven unpaid."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--pending-hours",
            type=int,
            default=24,
            help="Idle hours before a pending cart is removed (default: 24).",
        )
        parser.add_argument(
            "--failed-days",
            type=int,
            default=30,
            help="Idle days before a failed order is removed (default: 30).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="List the orders that would be processed without changing anything.",
        )

    def handle(self, *args, **options):
        self.dry_run = options["dry_run"]
        pending_hours = options["pending_hours"]
        failed_days = options["failed_days"]
        if pending_hours < 1 or failed_days < 1:
            raise CommandError("Retention periods must be positive integers.")

        now = timezone.now()
        outcomes = {}
        self._collect(
            status=Order.STATUS_PENDING,
            cutoff=now - timedelta(hours=pending_hours),
            outcomes=outcomes,
        )
        self._collect(
            status=Order.STATUS_FAILED,
            cutoff=now - timedelta(days=failed_days),
            outcomes=outcomes,
        )
        self._write_summary(outcomes)

    # --- candidate iteration ----------------------------------------------

    def _collect(self, *, status, cutoff, outcomes):
        """Process every idle order in one status and tally the outcomes."""
        order_ids = list(
            Order.objects.filter(status=status, updated_at__lt=cutoff)
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        for order_id in order_ids:
            outcome = self._process(order_id, status=status, cutoff=cutoff)
            outcomes[outcome] = outcomes.get(outcome, 0) + 1

    # --- per-order handling -----------------------------------------------

    def _process(self, order_id, *, status, cutoff):
        """Decide, and unless this is a dry run delete, one candidate order."""
        with transaction.atomic():
            # Locking the order serialises this decision with payment
            # initiation and verification, which lock the same row.
            order = (
                Order.objects.select_for_update()
                .filter(pk=order_id, status=status, updated_at__lt=cutoff)
                .first()
            )
            if order is None:
                return self._skip(order_id, "no longer eligible")
            attempts = list(order.payments.all())
            if not self._is_deletable(order, attempts):
                return self._keep(order, attempts)
            outcome, image_names = self._delete(order, attempts)
        # Files are removed only after the rows are committed; a storage
        # failure is logged and never aborts the run.
        self._delete_images(image_names)
        return outcome

    def _keep(self, order, attempts):
        label = self._label(order)
        if self._design_in_progress(order):
            logger.warning(
                "Kept order %s: its custom design is past the pending stage.",
                order.order_number,
            )
            self.stdout.write(
                f"{label}: {OUTCOME_LABELS[KEPT_DESIGN]} "
                f"({order.custom_design.status})."
            )
            return KEPT_DESIGN
        logger.warning(
            "Kept order %s: payment evidence %s",
            order.order_number,
            self._attempt_summary(attempts),
        )
        self.stdout.write(
            f"{label}: {OUTCOME_LABELS[KEPT_EVIDENCE]} "
            f"({self._attempt_summary(attempts)})."
        )
        return KEPT_EVIDENCE

    def _delete(self, order, attempts):
        label = self._label(order)
        summary = self._attempt_summary(attempts)
        if self.dry_run:
            self.stdout.write(f"[dry run] {label}: {OUTCOME_LABELS[DRY_RUN]}.")
            return DRY_RUN, []

        image_names = list(
            CustomDesignImage.objects.filter(design__order=order).values_list(
                "image", flat=True
            )
        )
        # Payment.order is PROTECT, so history is released explicitly first.
        Payment.objects.filter(order=order).delete()
        order.delete()

        logger.info(
            "Deleted order %s (%s) with payment attempts %s.",
            order.order_number,
            order.status,
            summary,
        )
        self.stdout.write(
            f"{label}: {OUTCOME_LABELS[DELETED]} (payment attempts: {summary})."
        )
        return DELETED, image_names

    # --- decisions --------------------------------------------------------

    def _is_deletable(self, order, attempts):
        """Whether nothing in this order can represent money or staff work."""
        if self._design_in_progress(order):
            return False
        return all(self._attempt_is_proven_unpaid(a) for a in attempts)

    @staticmethod
    def _attempt_is_proven_unpaid(payment):
        """True only when this attempt provably never captured money."""
        if payment.status != Payment.STATUS_FAILED:
            return False  # pending (live session) or successful (money moved)
        if payment.needs_reconciliation or payment.paid_at:
            return False  # gateway-confirmed money a human must resolve
        if not payment.authority or not str(payment.authority).isdigit():
            return True  # initiation never reached the gateway
        return payment.result_code == CONFIRMED_UNPAID_RESULT_CODE

    @staticmethod
    def _design_in_progress(order):
        """A design past ``pending`` is staff work, so keep its order."""
        design = getattr(order, "custom_design", None)
        return design is not None and design.status != CustomDesign.STATUS_PENDING

    # --- helpers ----------------------------------------------------------

    @staticmethod
    def _delete_images(image_names):
        """Drop design files after commit; a storage error is never fatal."""
        storage = CustomDesignImage._meta.get_field("image").storage
        for image_name in image_names:
            if not image_name:
                continue
            try:
                storage.delete(image_name)
            except Exception:
                logger.exception("Could not delete custom-design image %s.", image_name)

    def _skip(self, order_id, reason):
        logger.info("Skipped order %s: %s.", order_id, reason)
        self.stdout.write(f"order #{order_id}: {OUTCOME_LABELS[SKIPPED]} ({reason}).")
        return SKIPPED

    @staticmethod
    def _label(order):
        return f"order {order.order_number} (pk {order.pk}, {order.status})"

    @staticmethod
    def _attempt_summary(attempts):
        """A log-safe description of every attempt attached to the order."""
        if not attempts:
            return "none"
        return ", ".join(
            f"#{attempt.pk} status={attempt.status} "
            f"authority={attempt.authority or '-'} "
            f"result={attempt.result_code if attempt.result_code is not None else '-'}"
            f"{' reconciliation' if attempt.needs_reconciliation else ''}"
            for attempt in attempts
        )

    def _write_summary(self, outcomes):
        total = sum(outcomes.values())
        if not total:
            self.stdout.write(
                self.style.SUCCESS("No orders past their retention window.")
            )
            return
        self.stdout.write(
            self.style.SUCCESS(f"Reviewed {total} order(s) past retention.")
        )
        for outcome, count in sorted(outcomes.items()):
            self.stdout.write(f"  {count} {OUTCOME_LABELS[outcome]}")
