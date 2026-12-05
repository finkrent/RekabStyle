from decimal import Decimal
from unittest.mock import Mock

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.db.models.deletion import ProtectedError
from django.test import RequestFactory, TestCase
from django.urls import reverse

from config.forms import ThousandsDecimalField
from orders.admin import OrderItemOptionAdmin
from orders.models import DeliveryMethod, Order, OrderItem, OrderItemOption
from products.models import AttributeChoice, Product, ProductAttribute

from .tests import OrderTestBase

User = get_user_model()


class OrderAdminDeletionTests(OrderTestBase):
    def _order_with_option(self, user, address):
        order = self._create_order(user, address)
        attribute = ProductAttribute.objects.create(
            key="color", name="Color", input_type="select"
        )
        choice = AttributeChoice.objects.create(
            attribute=attribute, key="red", label="Red", price_delta=0
        )
        option = OrderItemOption.objects.create(
            item=order.items.get(),
            attribute=attribute,
            attribute_key="color",
            attribute_label="Color",
            input_type="select",
            choice=choice,
            choice_key="red",
            choice_label="Red",
            price_delta=0,
        )
        return order, option

    def test_superuser_can_delete_an_order_with_item_options(self):
        user, address = self._make_complete_user()
        order, option = self._order_with_option(user, address)
        superuser = User.objects.create_superuser(
            phone_number="09111111111", password="admin-pass-123"
        )
        self.client.force_login(superuser)
        url = reverse("admin:orders_order_delete", args=[order.pk])

        confirmation = self.client.get(url)
        self.assertEqual(confirmation.status_code, 200)
        response = self.client.post(url, {"post": "yes"})

        self.assertEqual(response.status_code, 302)
        self.assertFalse(Order.objects.filter(pk=order.pk).exists())
        self.assertFalse(OrderItemOption.objects.filter(pk=option.pk).exists())

    def test_non_superuser_staff_cannot_delete_item_options(self):
        staff = User.objects.create_user(
            phone_number="09111111111", is_staff=True
        )
        request = RequestFactory().get("/admin/")
        request.user = staff
        model_admin = OrderItemOptionAdmin(OrderItemOption, admin.site)

        self.assertFalse(model_admin.has_delete_permission(request))


class OrderAdminDisplayAndSearchTests(OrderTestBase):
    def setUp(self):
        super().setUp()
        user, _ = self._make_complete_user()
        self.order = Order.objects.create(
            pk=900001, order_number="ORDER-A", user=user
        )
        self.other_order = Order.objects.create(
            pk=900002, order_number="ORDER-B", user=user
        )
        superuser = User.objects.create_superuser(
            phone_number="09111111111", password="admin-pass-123"
        )
        self.client.force_login(superuser)
        self.url = reverse("admin:orders_order_changelist")

    def test_order_changelist_displays_id_column(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertIn("id", response.context["cl"].list_display)

    def test_order_changelist_search_finds_order_by_id(self):
        response = self.client.get(self.url, {"q": str(self.order.pk)})

        self.assertEqual(response.status_code, 200)
        results = list(response.context["cl"].result_list)
        self.assertIn(self.order, results)
        self.assertNotIn(self.other_order, results)

    def test_order_change_page_shows_the_id_as_read_only(self):
        response = self.client.get(
            reverse("admin:orders_order_change", args=[self.order.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("id", response.context["adminform"].readonly_fields)
        self.assertNotIn("id", response.context["adminform"].form.fields)
        self.assertContains(
            response, f'<div class="readonly">{self.order.pk}</div>'
        )


class ProductDeletionKeepsOrderSnapshotTests(OrderTestBase):
    """Order history must survive a product being hard-deleted.

    ``OrderItem.product`` is SET_NULL and each line snapshots its name and
    price at checkout, so removing the Product row only nulls the pointer.
    """

    def setUp(self):
        super().setUp()
        self.user, self.address = self._make_complete_user()
        self.order = self._create_order(self.user, self.address, quantity=2)
        self.item = self.order.items.get()

    def test_deleting_an_ordered_product_keeps_the_order_snapshot(self):
        product_pk = self.product.pk
        self.product.delete()

        self.item.refresh_from_db()
        self.assertIsNone(self.item.product_id)
        self.assertEqual(self.item.product_name, "Phone X")
        self.assertEqual(self.item.quantity, 2)
        self.assertEqual(self.item.total_price, 200000)

        self.order.refresh_from_db()
        self.assertEqual(self.order.total_price, 200000)
        self.assertFalse(Product.objects.filter(pk=product_pk).exists())

    def test_order_detail_still_renders_after_product_deletion(self):
        self.product.delete()
        self.client.force_login(self.user)

        response = self.client.get(reverse("order-detail", args=[self.order.pk]))

        self.assertEqual(response.status_code, 200)
        item = response.data["items"][0]
        self.assertIsNone(item["product"])
        self.assertEqual(item["product_name"], "Phone X")

    def test_superuser_can_delete_an_ordered_product_via_admin(self):
        superuser = User.objects.create_superuser(
            phone_number="09111111111", password="admin-pass-123"
        )
        self.client.force_login(superuser)
        url = reverse("admin:products_product_delete", args=[self.product.pk])

        self.assertEqual(self.client.get(url).status_code, 200)
        response = self.client.post(url, {"post": "yes"})

        self.assertEqual(response.status_code, 302)
        self.assertFalse(Product.objects.filter(pk=self.product.pk).exists())
        self.assertTrue(OrderItem.objects.filter(pk=self.item.pk).exists())


class UserSoftDeleteTests(OrderTestBase):
    """Users with history are deactivated, never hard-deleted."""

    def test_user_with_orders_cannot_be_hard_deleted(self):
        user, address = self._make_complete_user()
        order = self._create_order(user, address)

        with self.assertRaises(ProtectedError):
            user.delete()

        self.assertTrue(Order.objects.filter(pk=order.pk).exists())
        self.assertTrue(user.orders.filter(pk=order.pk).exists())

    def test_deactivating_a_user_keeps_the_order(self):
        user, address = self._make_complete_user()
        order = self._create_order(user, address)

        user.is_active = False
        user.save(update_fields=["is_active"])

        user.refresh_from_db()
        self.assertFalse(user.is_active)
        self.assertTrue(Order.objects.filter(pk=order.pk).exists())
class DeliveryMethodAdminAmountTests(TestCase):
    """The delivery fee is a Toman amount shown with grouping in the admin."""

    def test_price_delta_is_edited_with_grouping(self):
        model_admin = admin.site._registry[DeliveryMethod]
        request = RequestFactory().get("/admin/orders/deliverymethod/")
        request.user = Mock()
        request.user.has_perm.return_value = True

        field = model_admin.get_form(request).base_fields["price_delta"]

        self.assertIsInstance(field, ThousandsDecimalField)
        self.assertEqual(field.widget.format_value(Decimal("150000")), "150,000")



