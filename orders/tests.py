import json
import shutil
import tempfile
from io import BytesIO
from unittest import mock, skipUnless

from PIL import Image
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import Address
from orders.models import CustomDesign, DeliveryMethod, Order, OrderItemOption
from orders.serializers import OrderCreateSerializer
from orders.services.orders import create_order, update_order_items
from payments.services.payments import initiate_payment
from products.models import AttributeChoice, Category, Product, ProductAttribute, Subcategory
from payments.models import Payment

User = get_user_model()

ORDER_LIST_URL = reverse("order-list")
DELIVERY_METHODS_URL = reverse("delivery-method-list")

VALID_NATIONAL_ID = "0012345679"
VALID_NATIONAL_ID_2 = "0012345687"
PHONE = "09123456789"


def _image_file(fmt="PNG", size=(10, 10), name="design.png"):
    """A real in-memory image for multipart uploads."""
    buffer = BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(buffer, format=fmt)
    content_type = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}[fmt]
    return SimpleUploadedFile(name, buffer.getvalue(), content_type=content_type)


class OrderTestBase(TestCase):
    def setUp(self):
        self.category = Category.objects.create(name="General")
        self.product = Product.objects.create(name="Phone X", price=100000)
        self.product.categories.add(self.category)
        # Free default method: keeps pre-existing total assertions focused on
        # item pricing. Tests that need a charge create their own method.
        self.delivery_method = DeliveryMethod.objects.create(
            code="standard", name="Standard delivery", price_delta=0
        )

    def _make_complete_user(self, phone_number="09123456789", national_id=VALID_NATIONAL_ID):
        """A user whose profile passes the checkout gate, with one address."""
        user = User.objects.create_user(
            phone_number=phone_number,
            national_id=national_id,
            first_name="Ali",
            last_name="Rezaei",
        )
        address = Address.objects.create(
            user=user, address="Tehran, Vanak St. 1", postal_code="1234567890"
        )
        return user, address

    def _create_order(self, user, address, quantity=2):
        return create_order(
            user,
            items=[{"product": self.product, "quantity": quantity}],
            address=address,
        )


class OrderCreateTests(OrderTestBase):
    def test_authenticated_user_can_create_order(self):
        user, address = self._make_complete_user()
        self.client.force_login(user)
        response = self.client.post(
            ORDER_LIST_URL,
            {
                "items": [{"product_id": self.product.pk, "quantity": 2}],
                "address_id": address.pk,
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["total_price"], "200000")
        self.assertEqual(response.data["shipping_postal_code"], "1234567890")
        order = Order.objects.get(pk=response.data["id"])
        self.assertEqual(order.status, Order.STATUS_PENDING)
        self.assertEqual(order.shipping_address, "Tehran, Vanak St. 1")

    def test_empty_items_rejected(self):
        user, address = self._make_complete_user()
        self.client.force_login(user)
        response = self.client.post(
            ORDER_LIST_URL,
            {"items": [], "address_id": address.pk},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("at least one item", response.data["items"][0])
        self.assertFalse(Order.objects.filter(user=user).exists())

    def test_order_uses_latest_address_by_default(self):
        user, address = self._make_complete_user()
        newest = Address.objects.create(
            user=user, address="Tehran, Niavaran St. 2", postal_code="1111111111"
        )
        self.client.force_login(user)
        response = self.client.post(
            ORDER_LIST_URL,
            {"items": [{"product_id": self.product.pk, "quantity": 1}]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["shipping_address"], "Tehran, Niavaran St. 2")
        self.assertEqual(newest.postal_code, "1111111111")

    def test_order_without_any_address_rejected(self):
        user = User.objects.create_user(
            phone_number=PHONE,
            national_id=VALID_NATIONAL_ID,
            first_name="Ali",
            last_name="Rezaei",
        )
        self.client.force_login(user)
        response = self.client.post(
            ORDER_LIST_URL,
            {"items": [{"product_id": self.product.pk, "quantity": 1}]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("address", response.data["detail"])

    def test_cannot_use_another_users_address(self):
        user, _address = self._make_complete_user()
        other_user, other_address = self._make_complete_user(
            "09120000001", VALID_NATIONAL_ID_2
        )
        self.client.force_login(user)
        response = self.client.post(
            ORDER_LIST_URL,
            {
                "items": [{"product_id": self.product.pk, "quantity": 1}],
                "address_id": other_address.pk,
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 404)

    def test_order_preserves_purchase_time_price(self):
        user, address = self._make_complete_user()
        order = self._create_order(user, address)
        self.product.price = 999999
        self.product.save()
        item = order.items.first()
        self.assertEqual(item.unit_price, 100000)
        self.assertEqual(order.total_price, 200000)

    def test_incomplete_profile_cannot_checkout(self):
        # Has an address, but the profile itself is incomplete (no national ID/names).
        user = User.objects.create_user(phone_number=PHONE, first_name="Ali")
        Address.objects.create(user=user, address="Tehran", postal_code="1234567890")
        self.client.force_login(user)
        response = self.client.post(
            ORDER_LIST_URL,
            {"items": [{"product_id": self.product.pk, "quantity": 1}]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("profile", response.data["detail"])
        self.assertEqual(Order.objects.count(), 0)

    def test_anonymous_cannot_create_order(self):
        response = self.client.post(
            ORDER_LIST_URL,
            {"items": [{"product_id": self.product.pk, "quantity": 1}]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 401)

    def test_inactive_product_rejected(self):
        user, address = self._make_complete_user()
        self.client.force_login(user)
        self.product.is_active = False
        self.product.save()
        response = self.client.post(
            ORDER_LIST_URL,
            {"items": [{"product_id": self.product.pk, "quantity": 1}]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)


class OrderVisibilityTests(OrderTestBase):
    def test_user_list_returns_only_summary_fields(self):
        user, address = self._make_complete_user()
        order = self._create_order(user, address)
        order.delivery_method_name = "Standard delivery"
        order.save(update_fields=["delivery_method_name"])

        self.client.force_login(user)
        response = self.client.get(ORDER_LIST_URL)

        self.assertEqual(response.status_code, 200)
        summary = response.data["results"][0]
        self.assertEqual(
            set(summary),
            {
                "id",
                "order_number",
                "status",
                "total_price",
                "delivery_method_name",
                "payment_status",
                "payment_expires_at",
                "created_at",
            },
        )
        self.assertEqual(summary["delivery_method_name"], "Standard delivery")
        # No payment attempt yet.
        self.assertIsNone(summary["payment_status"])
        self.assertIsNone(summary["payment_expires_at"])
        detail = self.client.get(reverse("order-detail", args=[order.pk]))
        self.assertIn("items", detail.data)

    def test_user_sees_only_own_orders(self):
        user, address = self._make_complete_user()
        other, other_address = self._make_complete_user("09120000001", VALID_NATIONAL_ID_2)
        self._create_order(user, address)
        self._create_order(other, other_address)

        self.client.force_login(user)
        response = self.client.get(ORDER_LIST_URL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)

    def test_user_cannot_access_another_users_order(self):
        user, _address = self._make_complete_user()
        other, other_address = self._make_complete_user("09120000001", VALID_NATIONAL_ID_2)
        order = self._create_order(other, other_address)

        self.client.force_login(user)
        response = self.client.get(reverse("order-detail", args=[order.pk]))
        self.assertEqual(response.status_code, 404)

    def test_admin_sees_all_orders(self):
        user, address = self._make_complete_user()
        other, other_address = self._make_complete_user("09120000001", VALID_NATIONAL_ID_2)
        self._create_order(user, address)
        self._create_order(other, other_address)

        admin = User.objects.create_superuser(
            phone_number="09111111111", password="admin-pass-123"
        )
        self.client.force_login(admin)
        response = self.client.get(ORDER_LIST_URL)
        self.assertEqual(response.data["count"], 2)

    def test_superuser_list_includes_customer_full_name(self):
        user, address = self._make_complete_user()
        self._create_order(user, address)
        admin = User.objects.create_superuser(
            phone_number="09111111111", password="admin-pass-123"
        )

        self.client.force_login(admin)
        response = self.client.get(ORDER_LIST_URL)

        summary = response.data["results"][0]
        self.assertEqual(summary["customer_full_name"], "Ali Rezaei")
        self.assertNotIn("items", summary)
        self.assertNotIn("customer_phone_number", summary)

    def test_non_superuser_staff_list_omits_customer_full_name(self):
        user, address = self._make_complete_user()
        self._create_order(user, address)
        staff = User.objects.create_user(
            phone_number="09111111111", is_staff=True
        )

        self.client.force_login(staff)
        response = self.client.get(ORDER_LIST_URL)

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("customer_full_name", response.data["results"][0])

    def test_admin_detail_includes_customer_and_shipping_information(self):
        user, address = self._make_complete_user()
        order = self._create_order(user, address)

        admin = User.objects.create_superuser(
            phone_number="09111111111", password="admin-pass-123"
        )
        self.client.force_login(admin)
        response = self.client.get(reverse("order-detail", args=[order.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["customer_phone_number"], "09123456789")
        self.assertEqual(response.data["customer_national_id"], VALID_NATIONAL_ID)
        self.assertEqual(response.data["customer_first_name"], "Ali")
        self.assertEqual(response.data["customer_last_name"], "Rezaei")
        self.assertEqual(response.data["shipping_address"], "Tehran, Vanak St. 1")
        self.assertEqual(response.data["shipping_postal_code"], "1234567890")

    def test_user_detail_hides_sensitive_customer_information(self):
        user, address = self._make_complete_user()
        order = self._create_order(user, address)

        self.client.force_login(user)
        response = self.client.get(reverse("order-detail", args=[order.pk]))
        self.assertEqual(response.status_code, 200)
        for field in (
            "customer_phone_number",
            "customer_national_id",
            "customer_first_name",
            "customer_last_name",
        ):
            self.assertNotIn(field, response.data)


@skipUnless(
    settings.CUSTOM_DESIGN["ENABLED"], "Custom-design checkout is disabled"
)
class CheckoutCustomDesignTests(OrderTestBase):
    """POST /api/v1/orders/ with the "Custom Design" checkbox flow.

    The checkbox lives on the checkout page: when checked, the customer picks
    some of the submitted items for the custom-design list, writes a
    description and uploads 1-3 images. Selected items are priced +30%; the
    rest stay at the catalog price. Everything lands in one request, so the
    price snapshot is correct from the start.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Keep uploaded test files out of the real media root and clean up.
        cls._media_root = tempfile.mkdtemp(prefix="mimo-test-media-")
        cls._media_override = override_settings(MEDIA_ROOT=cls._media_root)
        cls._media_override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._media_override.disable()
        shutil.rmtree(cls._media_root, ignore_errors=True)
        super().tearDownClass()

    def _checkout_payload(self, products, quantities=None, custom_product_ids=None,
                          description=None, images=None, address_id=None):
        quantities = quantities or [1] * len(products)
        data = {
            "items": json.dumps(
                [
                    {"product_id": product.pk, "quantity": quantity}
                    for product, quantity in zip(products, quantities)
                ]
            ),
        }
        if custom_product_ids is not None:
            data["custom_design_product_ids"] = json.dumps(custom_product_ids)
        if description is not None:
            data["custom_design_description"] = description
        if images is not None:
            data["images"] = images
        if address_id:
            data["address_id"] = address_id
        return data

    def test_surcharge_applies_only_to_selected_items(self):
        user, address = self._make_complete_user()
        other = Product.objects.create(name="Mug", price=50000)
        self.client.force_login(user)
        response = self.client.post(
            ORDER_LIST_URL,
            self._checkout_payload(
                [self.product, other],
                [2, 1],
                custom_product_ids=[self.product.pk],
                description="Print my logo, matte finish",
                images=[_image_file()],
                address_id=address.pk,
            ),
        )
        self.assertEqual(response.status_code, 201)
        items = response.data["items"]
        # Phone X is custom: 100000 + 30% = 130000 (x2); Mug stays 50000.
        self.assertEqual(items[0]["unit_price"], "130000")
        self.assertEqual(items[0]["surcharge_percent"], "30.00")
        self.assertEqual(items[1]["unit_price"], "50000")
        self.assertEqual(items[1]["surcharge_percent"], "0.00")
        self.assertEqual(response.data["total_price"], "310000")
        design = response.data["custom_design"]
        self.assertEqual(design["description"], "Print my logo, matte finish")
        self.assertEqual(design["surcharge_percent"], "30.00")
        self.assertEqual(design["status"], "pending")
        self.assertEqual(design["order_items"], [items[0]["id"]])
        self.assertEqual(len(design["images"]), 1)
        order = Order.objects.get(pk=response.data["id"])
        image = order.custom_design.images.get(position=0)
        # Random server-generated path; user-supplied name never reaches disk.
        self.assertTrue(image.image.name.startswith("designs/"))
        self.assertTrue(image.image.name.endswith(".png"))

    def test_multipart_plain_order_without_design(self):
        """Multipart body without design fields behaves like a plain order."""
        user, address = self._make_complete_user()
        self.client.force_login(user)
        response = self.client.post(
            ORDER_LIST_URL,
            self._checkout_payload([self.product], [2], address_id=address.pk),
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["total_price"], "200000")
        self.assertIsNone(response.data["custom_design"])
        self.assertEqual(response.data["items"][0]["surcharge_percent"], "0.00")

    def test_json_plain_order_response_has_no_custom_design(self):
        user, address = self._make_complete_user()
        self.client.force_login(user)
        response = self.client.post(
            ORDER_LIST_URL,
            {"items": [{"product_id": self.product.pk, "quantity": 1}]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201)
        self.assertIsNone(response.data["custom_design"])

    def test_all_items_custom(self):
        user, _ = self._make_complete_user()
        self.client.force_login(user)
        response = self.client.post(
            ORDER_LIST_URL,
            self._checkout_payload(
                [self.product],
                [2],
                custom_product_ids=[self.product.pk],
                description="Print my logo",
                images=[_image_file()],
            ),
        )
        self.assertEqual(response.status_code, 201)
        # 100000 * 1.3 = 130000 x2 = 260000
        self.assertEqual(response.data["total_price"], "260000")
        self.assertEqual(len(response.data["custom_design"]["order_items"]), 1)

    def test_design_fields_without_selection_rejected(self):
        """Images/description without a selection are a 400 (no silent no-op)."""
        user, _ = self._make_complete_user()
        self.client.force_login(user)
        response = self.client.post(
            ORDER_LIST_URL,
            self._checkout_payload([self.product], images=[_image_file()]),
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("custom_design_product_ids", response.data)
        self.assertFalse(Order.objects.exists())

    def test_selection_requires_description(self):
        user, _ = self._make_complete_user()
        self.client.force_login(user)
        response = self.client.post(
            ORDER_LIST_URL,
            self._checkout_payload(
                [self.product],
                custom_product_ids=[self.product.pk],
                images=[_image_file()],
            ),
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("custom_design_description", response.data)
        self.assertFalse(Order.objects.exists())

    def test_selection_requires_images(self):
        user, _ = self._make_complete_user()
        self.client.force_login(user)
        response = self.client.post(
            ORDER_LIST_URL,
            self._checkout_payload(
                [self.product],
                custom_product_ids=[self.product.pk],
                description="Print my logo",
            ),
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("images", response.data)
        self.assertFalse(Order.objects.exists())

    def test_custom_ids_must_be_subset_of_items(self):
        user, _ = self._make_complete_user()
        other = Product.objects.create(name="Mug", price=50000)
        self.client.force_login(user)
        response = self.client.post(
            ORDER_LIST_URL,
            self._checkout_payload(
                [self.product],
                custom_product_ids=[self.product.pk, other.pk],
                description="Print my logo",
                images=[_image_file()],
            ),
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("custom_design_product_ids", response.data)
        self.assertFalse(Order.objects.exists())

    def test_requires_authentication(self):
        response = self.client.post(
            ORDER_LIST_URL,
            self._checkout_payload(
                [self.product],
                custom_product_ids=[self.product.pk],
                description="Print my logo",
                images=[_image_file()],
            ),
        )
        self.assertEqual(response.status_code, 401)

    def test_rejects_more_than_three_images(self):
        user, _ = self._make_complete_user()
        self.client.force_login(user)
        response = self.client.post(
            ORDER_LIST_URL,
            self._checkout_payload(
                [self.product],
                custom_product_ids=[self.product.pk],
                description="Print my logo",
                images=[_image_file() for _ in range(4)],
            ),
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("images", response.data)

    def test_rejects_non_image_content(self):
        """A text file renamed to .png is rejected by content sniffing."""
        user, _ = self._make_complete_user()
        self.client.force_login(user)
        fake = SimpleUploadedFile("design.png", b"definitely not an image", content_type="image/png")
        response = self.client.post(
            ORDER_LIST_URL,
            self._checkout_payload(
                [self.product],
                custom_product_ids=[self.product.pk],
                description="Print my logo",
                images=[fake],
            ),
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Order.objects.exists())

    def test_rejects_svg_content(self):
        """SVG is an XSS vector and must never pass the format allowlist."""
        user, _ = self._make_complete_user()
        self.client.force_login(user)
        svg = SimpleUploadedFile(
            "design.svg",
            b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
            content_type="image/svg+xml",
        )
        response = self.client.post(
            ORDER_LIST_URL,
            self._checkout_payload(
                [self.product],
                custom_product_ids=[self.product.pk],
                description="Print my logo",
                images=[svg],
            ),
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Order.objects.exists())

    def test_rejects_oversized_image(self):
        user, _ = self._make_complete_user()
        self.client.force_login(user)
        limit = {"CUSTOM_DESIGN": {**settings.CUSTOM_DESIGN, "MAX_IMAGE_BYTES": 10}}
        with override_settings(**limit):
            response = self.client.post(
                ORDER_LIST_URL,
                self._checkout_payload(
                    [self.product],
                    custom_product_ids=[self.product.pk],
                    description="Print my logo",
                    images=[_image_file()],
                ),
            )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Order.objects.exists())

    def test_rejects_oversized_dimensions(self):
        user, _ = self._make_complete_user()
        self.client.force_login(user)
        limit = {"CUSTOM_DESIGN": {**settings.CUSTOM_DESIGN, "MAX_IMAGE_DIMENSION": 50}}
        with override_settings(**limit):
            response = self.client.post(
                ORDER_LIST_URL,
                self._checkout_payload(
                    [self.product],
                    custom_product_ids=[self.product.pk],
                    description="Print my logo",
                    images=[_image_file(size=(100, 100))],
                ),
            )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Order.objects.exists())

    def test_rejects_incomplete_profile(self):
        user = User.objects.create_user(phone_number=PHONE, national_id=VALID_NATIONAL_ID)
        self.client.force_login(user)
        response = self.client.post(
            ORDER_LIST_URL,
            self._checkout_payload(
                [self.product],
                custom_product_ids=[self.product.pk],
                description="Print my logo",
                images=[_image_file()],
            ),
        )
        self.assertEqual(response.status_code, 400)

    def test_rejects_overlong_description(self):
        user, _ = self._make_complete_user()
        self.client.force_login(user)
        response = self.client.post(
            ORDER_LIST_URL,
            self._checkout_payload(
                [self.product],
                custom_product_ids=[self.product.pk],
                description="x" * (settings.CUSTOM_DESIGN["DESCRIPTION_MAX_LENGTH"] + 1),
                images=[_image_file()],
            ),
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("custom_design_description", response.data)

    def test_rejects_invalid_items_json(self):
        user, _ = self._make_complete_user()
        self.client.force_login(user)
        response = self.client.post(
            ORDER_LIST_URL,
            {
                "items": "not-json",
                "custom_design_product_ids": json.dumps([1]),
                "custom_design_description": "ok",
                "images": [_image_file()],
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("items", response.data)

    def test_inactive_product_rejected(self):
        user, _ = self._make_complete_user()
        self.client.force_login(user)
        self.product.is_active = False
        self.product.save()
        response = self.client.post(
            ORDER_LIST_URL,
            self._checkout_payload(
                [self.product],
                custom_product_ids=[self.product.pk],
                description="Print my logo",
                images=[_image_file()],
            ),
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Order.objects.exists())


@skipUnless(
    not settings.CUSTOM_DESIGN["ENABLED"], "Custom-design checkout is enabled"
)
class CustomDesignDisabledTests(OrderTestBase):
    """The custom-design intake is off (settings.CUSTOM_DESIGN["ENABLED"]).

    POST /orders/ neither validates nor prices the design fields: a stale
    frontend may still send them and the request must succeed as a plain
    order. The read side is untouched, so historical designs keep
    rendering. Re-enabling (env CUSTOM_DESIGN_ENABLED=True) restores the
    full flow and CheckoutCustomDesignTests above.
    """

    def test_serializer_contract_hides_design_fields(self):
        fields = OrderCreateSerializer().fields
        for name in (
            "custom_design_product_ids",
            "custom_design_description",
            "images",
        ):
            self.assertNotIn(name, fields)

    def test_design_fields_are_ignored_at_checkout(self):
        """A stale frontend may still send design fields; they are a no-op."""
        user, address = self._make_complete_user()
        other = Product.objects.create(name="Mug", price=50000)
        self.client.force_login(user)
        response = self.client.post(
            ORDER_LIST_URL,
            {
                "items": json.dumps(
                    [
                        {"product_id": self.product.pk, "quantity": 2},
                        {"product_id": other.pk, "quantity": 1},
                    ]
                ),
                "custom_design_product_ids": json.dumps([self.product.pk]),
                "custom_design_description": "Print my logo, matte finish",
                "images": [_image_file()],
                "address_id": address.pk,
            },
        )
        self.assertEqual(response.status_code, 201)
        # No surcharge anywhere: every item stays at the catalog price.
        for item in response.data["items"]:
            self.assertEqual(item["surcharge_percent"], "0.00")
        self.assertEqual(response.data["total_price"], "250000")
        self.assertIsNone(response.data["custom_design"])
        self.assertFalse(CustomDesign.objects.exists())


class OrderUpdateTests(OrderTestBase):
    """PATCH /api/v1/orders/{id}/ - replace a pending order's items (cart-sync)."""

    def _url(self, order):
        return reverse("order-detail", args=[order.pk])

    def _patch(self, order, items):
        return self.client.patch(
            self._url(order),
            {"items": items},
            content_type="application/json",
        )

    def test_owner_can_add_and_change_items(self):
        user, address = self._make_complete_user()
        order = self._create_order(user, address, quantity=2)
        other = Product.objects.create(name="Charger", price=50000)
        other.categories.add(self.category)
        self.client.force_login(user)
        response = self._patch(
            order,
            [
                {"product_id": self.product.pk, "quantity": 1},
                {"product_id": other.pk, "quantity": 3},
            ],
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["total_price"], "250000")
        self.assertEqual(response.data["status"], Order.STATUS_PENDING)
        order.refresh_from_db()
        self.assertEqual(order.items.count(), 2)
        quantities = {item.product_id: item.quantity for item in order.items.all()}
        self.assertEqual(quantities, {self.product.pk: 1, other.pk: 3})

    def test_item_omitted_from_payload_is_removed(self):
        user, address = self._make_complete_user()
        order = self._create_order(user, address, quantity=2)
        other = Product.objects.create(name="Case", price=5000)
        other.categories.add(self.category)
        self.client.force_login(user)
        response = self._patch(order, [{"product_id": other.pk, "quantity": 1}])
        self.assertEqual(response.status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.items.count(), 1)
        self.assertEqual(order.items.get().product_id, other.pk)
        self.assertEqual(order.total_price, 5000)

    def test_patched_items_use_current_product_price(self):
        user, address = self._make_complete_user()
        order = self._create_order(user, address, quantity=2)  # snapshotted at 100000
        self.product.price = 120000
        self.product.save()
        self.client.force_login(user)
        response = self._patch(order, [{"product_id": self.product.pk, "quantity": 1}])
        self.assertEqual(response.status_code, 200)
        order.refresh_from_db()
        item = order.items.get()
        self.assertEqual(item.unit_price, 120000)
        self.assertEqual(order.total_price, 120000)

    def test_non_pending_order_cannot_be_patched(self):
        user, address = self._make_complete_user()
        order = self._create_order(user, address, quantity=2)
        order.status = Order.STATUS_PAID
        order.save()
        self.client.force_login(user)
        for items in ([{"product_id": self.product.pk, "quantity": 5}], []):
            with self.subTest(items=items):
                response = self._patch(order, items)
                self.assertEqual(response.status_code, 400)
        order.refresh_from_db()
        self.assertEqual(order.items.get().quantity, 2)

    def test_order_with_custom_design_cannot_be_patched(self):
        user, address = self._make_complete_user()
        order = self._create_order(user, address, quantity=2)
        design = CustomDesign.objects.create(order=order, description="Print my logo")
        design.order_items.set(order.items.all())
        self.client.force_login(user)
        for items in ([{"product_id": self.product.pk, "quantity": 1}], []):
            with self.subTest(items=items):
                response = self._patch(order, items)
                self.assertEqual(response.status_code, 400)
        order.refresh_from_db()
        self.assertEqual(order.items.get().quantity, 2)

    def test_other_users_order_returns_404(self):
        user, address = self._make_complete_user()
        order = self._create_order(user, address)
        other_user, _ = self._make_complete_user(
            phone_number="09123456788", national_id=VALID_NATIONAL_ID_2
        )
        self.client.force_login(other_user)
        response = self._patch(order, [{"product_id": self.product.pk, "quantity": 1}])
        self.assertEqual(response.status_code, 404)

    def test_unauthenticated_returns_401(self):
        user, address = self._make_complete_user()
        order = self._create_order(user, address)
        response = self._patch(order, [{"product_id": self.product.pk, "quantity": 1}])
        self.assertEqual(response.status_code, 401)

    def test_put_is_not_allowed(self):
        user, address = self._make_complete_user()
        order = self._create_order(user, address, quantity=2)
        self.client.force_login(user)
        for items in ([{"product_id": self.product.pk, "quantity": 1}], []):
            with self.subTest(items=items):
                response = self.client.put(
                    self._url(order),
                    {"items": items},
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 405)
        order.refresh_from_db()
        self.assertEqual(order.items.get().quantity, 2)

    def test_inactive_product_rejected_and_order_unchanged(self):
        user, address = self._make_complete_user()
        order = self._create_order(user, address, quantity=2)
        self.product.is_active = False
        self.product.save()
        self.client.force_login(user)
        response = self._patch(order, [{"product_id": self.product.pk, "quantity": 1}])
        self.assertEqual(response.status_code, 400)
        order.refresh_from_db()
        self.assertEqual(order.items.count(), 1)
        self.assertEqual(order.total_price, 200000)

    def test_empty_items_clear_the_pending_order_for_reuse(self):
        user, address = self._make_complete_user()
        order = self._create_order(user, address, quantity=2)
        order_number = order.order_number
        self.client.force_login(user)
        response = self._patch(order, [])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["id"], order.pk)
        self.assertEqual(response.data["order_number"], order_number)
        self.assertEqual(response.data["status"], Order.STATUS_PENDING)
        self.assertEqual(response.data["items"], [])
        self.assertEqual(response.data["total_price"], "0")
        order.refresh_from_db()
        self.assertEqual(order.order_number, order_number)
        self.assertEqual(order.status, Order.STATUS_PENDING)
        self.assertEqual(order.items.count(), 0)
        self.assertEqual(order.total_price, 0)
        self.assertEqual(Order.objects.filter(pk=order.pk).count(), 1)

    def test_an_emptied_order_can_be_refilled_later(self):
        user, address = self._make_complete_user()
        order = self._create_order(user, address, quantity=2)
        self.client.force_login(user)
        empty_response = self._patch(order, [])
        self.assertEqual(empty_response.status_code, 200)

        response = self._patch(order, [{"product_id": self.product.pk, "quantity": 3}])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["id"], order.pk)
        self.assertEqual(response.data["status"], Order.STATUS_PENDING)
        self.assertEqual(response.data["total_price"], "300000")
        order.refresh_from_db()
        self.assertEqual(order.items.count(), 1)
        self.assertEqual(order.items.get().quantity, 3)

    def test_empty_order_retains_the_saved_delivery_fee(self):
        method = DeliveryMethod.objects.create(
            code="express", name="Express delivery", price_delta=50000
        )
        user, address = self._make_complete_user()
        order = self._create_order(user, address, quantity=2)
        order.delivery_method = method
        order.delivery_method_code = method.code
        order.delivery_method_name = method.name
        order.delivery_fee = method.price_delta
        order.total_price += order.delivery_fee
        order.save()
        self.client.force_login(user)

        response = self._patch(order, [])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["delivery_fee"], "50000")
        self.assertEqual(response.data["total_price"], "50000")
        self.assertEqual(response.data["items"], [])
        order.refresh_from_db()
        self.assertEqual(order.items.count(), 0)
        self.assertEqual(order.delivery_method, method)
        self.assertEqual(order.total_price, 50000)

    def test_a_pending_payment_attempt_locks_the_order_items(self):
        user, address = self._make_complete_user()
        order = self._create_order(user, address, quantity=2)
        Payment.objects.create(order=order, amount=order.total_price)

        self.client.force_login(user)
        for items in ([{"product_id": self.product.pk, "quantity": 1}], []):
            with self.subTest(items=items):
                response = self._patch(order, items)

                self.assertEqual(response.status_code, 400)
                self.assertIn("payment", response.data["detail"].lower())
        order.refresh_from_db()
        self.assertEqual(order.items.get().quantity, 2)
        self.assertEqual(order.total_price, 200000)

    def test_a_non_pending_order_cannot_be_edited_in_the_service(self):
        user, address = self._make_complete_user()
        order = self._create_order(user, address, quantity=2)
        original = Order.objects.get(pk=order.pk)
        original.status = Order.STATUS_PAID
        original.save(update_fields=["status"])

        with self.assertRaisesMessage(Exception, "Only pending orders can be edited."):
            update_order_items(original, [{"product": self.product, "quantity": 1}])

        order.refresh_from_db()
        self.assertEqual(order.items.get().quantity, 2)

    def test_a_non_list_empty_value_cannot_clear_an_order_in_the_service(self):
        user, address = self._make_complete_user()
        order = self._create_order(user, address, quantity=2)

        with self.assertRaisesMessage(Exception, "An order must contain at least one item."):
            update_order_items(order, None)

        order.refresh_from_db()
        self.assertEqual(order.items.get().quantity, 2)
        self.assertEqual(order.total_price, 200000)

    def test_invalid_items_json_rejected(self):
        user, address = self._make_complete_user()
        order = self._create_order(user, address, quantity=2)
        self.client.force_login(user)
        response = self._patch(order, "not-json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("items", response.data)


class OrderOptionsTests(OrderTestBase):
    """POST /api/v1/orders/ with subcategory attributes and selected options."""

    def setUp(self):
        super().setUp()
        self.subcategory = Subcategory.objects.create(
            category=self.category, name="Floor Mats"
        )
        self.product.subcategories.add(self.subcategory)
        self.car_type = ProductAttribute.objects.create(
            key="car_type",
            name="Car type",
            input_type=ProductAttribute.INPUT_SELECT,
            is_required=True,
        )
        self.sedan = AttributeChoice.objects.create(
            attribute=self.car_type, key="sedan", label="Sedan", price_delta=0
        )
        self.offroad = AttributeChoice.objects.create(
            attribute=self.car_type, key="offroad", label="Offroad", price_delta=200000
        )
        self.car_model = ProductAttribute.objects.create(
            key="car_model",
            name="Car model",
            input_type=ProductAttribute.INPUT_TEXT,
            is_required=True,
        )
        self.piece_count = ProductAttribute.objects.create(
            key="piece_count",
            name="Piece count",
            input_type=ProductAttribute.INPUT_SELECT,
            is_required=False,
        )
        self.four_piece = AttributeChoice.objects.create(
            attribute=self.piece_count, key="four_piece", label="4", price_delta=300000
        )
        # Attributes are standalone rows; the subcategory selects the ones
        # whose options apply to its products.
        self.subcategory.attributes.add(self.car_type, self.car_model, self.piece_count)

    def _item(self, options=None, quantity=1, with_subcategory=True):
        item = {"product_id": self.product.pk, "quantity": quantity}
        if with_subcategory:
            item["subcategory_id"] = self.subcategory.pk
        if options is not None:
            item["selected_options"] = options
        return item

    def _checkout(self, items):
        return self.client.post(
            ORDER_LIST_URL, {"items": items}, content_type="application/json"
        )

    def _valid_options(self):
        return [
            {"option_key": "car_type", "choice_key": "offroad"},
            {"option_key": "car_model", "value": "Peugeot 207"},
        ]

    def test_valid_select_and_text_options_are_accepted_and_priced(self):
        user, address = self._make_complete_user()
        self.client.force_login(user)
        options = self._valid_options() + [
            {"option_key": "piece_count", "choice_key": "four_piece"}
        ]
        response = self._checkout([self._item(options, quantity=2)])
        self.assertEqual(response.status_code, 201)
        # 100000 base + 200000 offroad + 300000 four-piece = 600000 per unit
        self.assertEqual(response.data["items"][0]["unit_price"], "600000")
        self.assertEqual(response.data["items"][0]["total_price"], "1200000")
        self.assertEqual(response.data["total_price"], "1200000")
        saved = {opt["attribute_key"]: opt for opt in response.data["items"][0]["options"]}
        self.assertEqual(set(saved), {"car_type", "car_model", "piece_count"})
        self.assertEqual(saved["car_type"]["choice_key"], "offroad")
        self.assertEqual(saved["car_type"]["price_delta"], "200000")
        self.assertEqual(saved["car_model"]["text_value"], "Peugeot 207")
        self.assertEqual(saved["car_model"]["price_delta"], "0")

    def test_missing_required_select_attribute_rejected(self):
        user, address = self._make_complete_user()
        self.client.force_login(user)
        options = [{"option_key": "car_model", "value": "Peugeot 207"}]
        response = self._checkout([self._item(options)])
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Order.objects.filter(user=user).exists())

    def test_missing_required_text_attribute_rejected(self):
        user, address = self._make_complete_user()
        self.client.force_login(user)
        options = [{"option_key": "car_type", "choice_key": "sedan"}]
        response = self._checkout([self._item(options)])
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Order.objects.filter(user=user).exists())

    def test_invalid_choice_key_rejected(self):
        user, address = self._make_complete_user()
        self.client.force_login(user)
        options = self._valid_options() + [
            {"option_key": "piece_count", "choice_key": "does_not_exist"}
        ]
        response = self._checkout([self._item(options)])
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Order.objects.filter(user=user).exists())

    def test_attribute_not_selected_on_the_reference_subcategory_rejected(self):
        # The attribute exists (and even has a choice), but the item's
        # reference subcategory does not select it, so it is rejected.
        color = ProductAttribute.objects.create(
            key="color",
            name="Color",
            input_type=ProductAttribute.INPUT_SELECT,
            is_required=False,
        )
        AttributeChoice.objects.create(
            attribute=color, key="red", label="Red", price_delta=0
        )
        user, address = self._make_complete_user()
        self.client.force_login(user)
        options = self._valid_options() + [
            {"option_key": "color", "choice_key": "red"}
        ]
        response = self._checkout([self._item(options)])
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Order.objects.filter(user=user).exists())

    def test_shared_attribute_is_accepted_for_every_selecting_subcategory(self):
        """One attribute definition serves several subcategories: the same
        option_key/choice_key payload works on each of them."""
        other = Subcategory.objects.create(category=self.category, name="Covers")
        other_product = Product.objects.create(name="Cover Y", price=80000)
        other_product.categories.add(self.category)
        other_product.subcategories.add(other)
        other.attributes.add(self.car_type)
        user, address = self._make_complete_user()
        self.client.force_login(user)
        response = self._checkout(
            [
                self._item(self._valid_options()),
                {
                    "product_id": other_product.pk,
                    "quantity": 1,
                    "subcategory_id": other.pk,
                    "selected_options": [
                        {"option_key": "car_type", "choice_key": "offroad"}
                    ],
                },
            ]
        )
        self.assertEqual(response.status_code, 201)
        saved = {opt["attribute_key"] for opt in response.data["items"][1]["options"]}
        self.assertEqual(saved, {"car_type"})
        # 80000 base + 200000 offroad, sharing the attribute with the other item.
        self.assertEqual(response.data["items"][1]["unit_price"], "280000")

    def test_inactive_attribute_rejected(self):
        self.car_model.is_active = False
        self.car_model.save()
        user, address = self._make_complete_user()
        self.client.force_login(user)
        response = self._checkout([self._item(self._valid_options())])
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Order.objects.filter(user=user).exists())

    def test_duplicate_attribute_submission_rejected(self):
        user, address = self._make_complete_user()
        self.client.force_login(user)
        options = self._valid_options() + [
            {"option_key": "car_type", "choice_key": "sedan"}
        ]
        response = self._checkout([self._item(options)])
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Order.objects.filter(user=user).exists())

    def test_unknown_option_key_rejected(self):
        user, address = self._make_complete_user()
        self.client.force_login(user)
        options = self._valid_options() + [
            {"option_key": "no_such_option", "choice_key": "x"}
        ]
        response = self._checkout([self._item(options)])
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Order.objects.filter(user=user).exists())

    def test_legacy_id_fields_are_rejected(self):
        """option_id/choice_id are gone from the contract; keys only."""
        user, address = self._make_complete_user()
        self.client.force_login(user)
        options = [{"option_id": self.car_type.pk, "choice_id": self.offroad.pk}]
        response = self._checkout([self._item(options)])
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Order.objects.filter(user=user).exists())

    def test_response_options_expose_keys_not_ids(self):
        user, address = self._make_complete_user()
        self.client.force_login(user)
        response = self._checkout([self._item(self._valid_options())])
        self.assertEqual(response.status_code, 201)
        for opt in response.data["items"][0]["options"]:
            self.assertNotIn("attribute_id", opt)
            self.assertNotIn("choice_id", opt)
            self.assertIn("attribute_key", opt)
            self.assertIn("input_type", opt)

    def test_optional_attribute_can_be_omitted(self):
        user, address = self._make_complete_user()
        self.client.force_login(user)
        response = self._checkout([self._item(self._valid_options())])
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["total_price"], "300000")

    def test_zero_cost_choice_works(self):
        user, address = self._make_complete_user()
        self.client.force_login(user)
        options = [
            {"option_key": "car_type", "choice_key": "sedan"},
            {"option_key": "car_model", "value": "Peugeot 207"},
        ]
        response = self._checkout([self._item(options, quantity=2)])
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["items"][0]["unit_price"], "100000")
        self.assertEqual(response.data["total_price"], "200000")

    def test_select_attribute_rejects_text_value(self):
        user, address = self._make_complete_user()
        self.client.force_login(user)
        options = [
            {"option_key": "car_type", "value": "anything"},
            {"option_key": "car_model", "value": "Peugeot 207"},
        ]
        response = self._checkout([self._item(options)])
        self.assertEqual(response.status_code, 400)

    def test_text_attribute_rejects_choice_key(self):
        user, address = self._make_complete_user()
        self.client.force_login(user)
        options = [
            {"option_key": "car_type", "choice_key": "sedan"},
            {"option_key": "car_model", "choice_key": "sedan"},
        ]
        response = self._checkout([self._item(options)])
        self.assertEqual(response.status_code, 400)

    def test_unexpected_option_fields_rejected(self):
        user, address = self._make_complete_user()
        self.client.force_login(user)
        options = self._valid_options() + [
            {"option_key": "piece_count", "choice_key": "four_piece", "price_delta": 1}
        ]
        response = self._checkout([self._item(options)])
        self.assertEqual(response.status_code, 400)

    def test_client_supplied_item_price_is_ignored(self):
        user, address = self._make_complete_user()
        self.client.force_login(user)
        item = self._item(self._valid_options())
        item["price"] = 1
        item["unit_price"] = 1
        response = self._checkout([item])
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["items"][0]["unit_price"], "300000")

    def test_subcategory_membership_is_enforced(self):
        other = Subcategory.objects.create(category=self.category, name="Covers")
        user, address = self._make_complete_user()
        self.client.force_login(user)
        item = self._item(self._valid_options())
        item["subcategory_id"] = other.pk
        response = self._checkout([item])
        self.assertEqual(response.status_code, 400)

    def test_inactive_subcategory_id_rejected(self):
        retired = Subcategory.objects.create(
            category=self.category, name="Retired", is_active=False
        )
        self.product.subcategories.add(retired)
        user, address = self._make_complete_user()
        self.client.force_login(user)
        item = self._item(self._valid_options())
        item["subcategory_id"] = retired.pk
        response = self._checkout([item])
        self.assertEqual(response.status_code, 400)
        self.assertIn("subcategory_id", response.data["items"][0])

    def test_multi_subcategory_options_require_reference(self):
        other = Subcategory.objects.create(category=self.category, name="Covers")
        self.product.subcategories.add(other)
        # Both subcategories have attributes selected -> ambiguous, never guessed.
        color = ProductAttribute.objects.create(
            key="color",
            name="Color",
            input_type=ProductAttribute.INPUT_TEXT,
            is_required=False,
        )
        other.attributes.add(color)
        user, address = self._make_complete_user()
        self.client.force_login(user)
        response = self._checkout([self._item(self._valid_options(), with_subcategory=False)])
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Order.objects.filter(user=user).exists())

    def test_option_snapshots_survive_definition_changes(self):
        user, address = self._make_complete_user()
        self.client.force_login(user)
        response = self._checkout([self._item(self._valid_options())])
        self.assertEqual(response.status_code, 201)
        order_id = response.data["id"]

        self.car_type.name = "Vehicle type"
        self.car_type.is_active = False
        self.car_type.save()
        self.offroad.label = "4x4"
        self.offroad.price_delta = 999999
        self.offroad.save()
        self.car_model.name = "Model"
        self.car_model.save()

        detail = self.client.get(reverse("order-detail", args=[order_id]))
        self.assertEqual(detail.status_code, 200)
        saved = {opt["attribute_key"]: opt for opt in detail.data["items"][0]["options"]}
        self.assertEqual(saved["car_type"]["attribute_label"], "Car type")
        self.assertEqual(saved["car_type"]["choice_label"], "Offroad")
        self.assertEqual(saved["car_type"]["price_delta"], "200000")
        self.assertEqual(saved["car_model"]["attribute_label"], "Car model")
        self.assertEqual(saved["car_model"]["text_value"], "Peugeot 207")
        self.assertEqual(saved["car_model"]["price_delta"], "0")

    def test_failed_validation_creates_no_partial_order(self):
        user, address = self._make_complete_user()
        self.client.force_login(user)
        options = [{"option_key": "car_type", "choice_key": "offroad"}]
        response = self._checkout([self._item(options)])
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Order.objects.filter(user=user).exists())
        self.assertEqual(OrderItemOption.objects.count(), 0)

    def test_payment_initiate_uses_backend_calculated_total(self):
        user, address = self._make_complete_user()
        self.client.force_login(user)
        options = self._valid_options() + [
            {"option_key": "piece_count", "choice_key": "four_piece"}
        ]
        response = self._checkout([self._item(options)])
        order = Order.objects.get(pk=response.data["id"])
        with mock.patch(
            "payments.services.payments.request_payment", return_value="TRACK123"
        ) as mocked:
            payment = initiate_payment(
                order,
                "http://testserver/api/v1/payments/callback/",
                self.delivery_method,
            )
        self.assertEqual(payment.amount, order.total_price)
        self.assertEqual(mocked.call_args.kwargs["amount"], order.total_price)


class DeliveryMethodTests(OrderTestBase):
    """Delivery is selected when payment is initiated, not at order creation."""

    def _charged_method(self, price_delta=50000):
        return DeliveryMethod.objects.create(
            code="express", name="Express delivery", price_delta=price_delta
        )

    def _initiate(self, order, method):
        return self.client.post(
            reverse("payment-initiate"),
            {"order_id": order.pk, "delivery_method": method.code},
            content_type="application/json",
        )

    def test_checkout_creates_an_order_without_a_delivery_method(self):
        user, address = self._make_complete_user()
        self.client.force_login(user)
        response = self.client.post(
            ORDER_LIST_URL,
            {"items": [{"product_id": self.product.pk, "quantity": 1}]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["total_price"], "100000")
        self.assertEqual(response.data["delivery_fee"], "0")
        self.assertEqual(response.data["delivery_method"], "")
        self.assertIsNone(Order.objects.get().delivery_method)

    def test_payment_requires_delivery_method(self):
        user, address = self._make_complete_user()
        order = self._create_order(user, address)
        self.client.force_login(user)
        response = self.client.post(
            reverse("payment-initiate"),
            {"order_id": order.pk},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("delivery_method", response.data)
        self.assertFalse(Payment.objects.exists())

    def test_unknown_and_inactive_methods_are_rejected_at_payment(self):
        inactive = DeliveryMethod.objects.create(
            code="pickup", name="Pickup", price_delta=0, is_active=False
        )
        user, address = self._make_complete_user()
        order = self._create_order(user, address)
        self.client.force_login(user)
        # An unknown code fails request validation; an inactive one is rejected
        # when the session is created, so an order whose locked method was
        # deactivated later can still resume its existing session.
        for code in ("does-not-exist", inactive.code):
            response = self.client.post(
                reverse("payment-initiate"),
                {"order_id": order.pk, "delivery_method": code},
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 400)
            self.assertIn(
                "This delivery method is not available.", str(dict(response.data))
            )
        self.assertFalse(Payment.objects.exists())

    def test_delivery_fee_is_added_when_payment_is_initiated(self):
        method = self._charged_method()
        user, address = self._make_complete_user()
        order = self._create_order(user, address)
        self.client.force_login(user)
        with mock.patch("payments.services.payments.request_payment", return_value="12345"):
            response = self._initiate(order, method)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(int(response.data["amount"]), 250000)
        order.refresh_from_db()
        self.assertEqual(order.delivery_method, method)
        self.assertEqual(order.delivery_method_name, "Express delivery")
        self.assertEqual(order.delivery_fee, 50000)
        self.assertEqual(order.total_price, 250000)

    def test_payment_snapshots_current_delivery_configuration(self):
        method = self._charged_method()
        user, address = self._make_complete_user()
        order = self._create_order(user, address)
        stale = DeliveryMethod.objects.get(pk=method.pk)
        DeliveryMethod.objects.filter(pk=method.pk).update(
            price_delta=90000, name="Updated express"
        )
        with mock.patch("payments.services.payments.request_payment", return_value="12345"):
            payment = initiate_payment(order, "http://testserver/callback/", stale)
        self.assertEqual(payment.amount, 290000)
        self.assertEqual(payment.order.delivery_method_name, "Updated express")

    def test_inactive_method_is_rejected_inside_payment_transaction(self):
        method = self._charged_method()
        user, address = self._make_complete_user()
        order = self._create_order(user, address)
        stale = DeliveryMethod.objects.get(pk=method.pk)
        DeliveryMethod.objects.filter(pk=method.pk).update(is_active=False)
        with self.assertRaisesMessage(Exception, "This delivery method is not available."):
            initiate_payment(order, "http://testserver/callback/", stale)
        self.assertFalse(Payment.objects.exists())

    def test_retry_does_not_charge_delivery_twice(self):
        method = self._charged_method()
        user, address = self._make_complete_user()
        order = self._create_order(user, address)
        with mock.patch("payments.services.payments.request_payment", side_effect=Exception("down")):
            with self.assertRaises(Exception):
                initiate_payment(order, "http://testserver/callback/", method)
        self.assertEqual(Order.objects.get(pk=order.pk).total_price, 250000)
        with mock.patch("payments.services.payments.request_payment", return_value="67890"):
            payment = initiate_payment(order, "http://testserver/callback/", method)
        self.assertEqual(payment.amount, 250000)
        self.assertEqual(Order.objects.get(pk=order.pk).total_price, 250000)

    def test_item_edit_keeps_the_saved_delivery_fee(self):
        method = self._charged_method()
        user, address = self._make_complete_user()
        order = self._create_order(user, address)
        order.delivery_method = method
        order.delivery_method_code = method.code
        order.delivery_method_name = method.name
        order.delivery_fee = method.price_delta
        order.total_price += order.delivery_fee
        order.save()
        self.client.force_login(user)
        response = self.client.patch(
            reverse("order-detail", args=[order.pk]),
            {"items": [{"product_id": self.product.pk, "quantity": 1}]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["delivery_fee"], "50000")
        self.assertEqual(response.data["total_price"], "150000")

    def test_active_methods_are_listed_publicly(self):
        self._charged_method()
        DeliveryMethod.objects.create(
            code="pickup", name="Pickup", price_delta=0, is_active=False
        )
        response = self.client.get(DELIVERY_METHODS_URL)
        self.assertEqual(response.status_code, 200)
        by_code = {method["code"]: method for method in response.data}
        self.assertEqual(set(by_code), {"standard", "express"})
        self.assertEqual(by_code["express"]["name"], "Express delivery")
        self.assertEqual(by_code["express"]["price_delta"], "50000")
        self.assertEqual(by_code["standard"]["price_delta"], "0")

