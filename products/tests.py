from decimal import Decimal
from unittest.mock import Mock

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import reverse

from config.forms import ThousandsDecimalField
from products.admin import DUPLICATE_SUFFIX, ProductAdminForm
from products.models import AttributeChoice, BestSeller, Category, Product, ProductAttribute, Subcategory

User = get_user_model()


PRODUCT_LIST_URL = reverse("product-list")
CATEGORY_LIST_URL = reverse("category-list")
SUBCATEGORY_LIST_URL = reverse("subcategory-list")
BEST_SELLER_URL = reverse("best-seller-list")


class ProductApiTests(TestCase):
    """Products belong to many categories/subcategories through M2M relations."""

    def setUp(self):
        self.electronics = Category.objects.create(name="Electronics")
        self.home = Category.objects.create(name="Home & Kitchen")
        self.phones = Subcategory.objects.create(category=self.electronics, name="Mobile Phones")
        self.audio = Subcategory.objects.create(category=self.electronics, name="Audio")
        self.blenders = Subcategory.objects.create(category=self.home, name="Blenders")
        self.product = Product.objects.create(
            name="Phone X",
            description="A smart phone",
            price=25000000,
        )
        self.product.categories.add(self.electronics, self.home)
        self.product.subcategories.add(self.phones, self.blenders)
        hidden = Product.objects.create(name="Hidden Item", price=1000, is_active=False)
        hidden.categories.add(self.electronics)

    def test_product_list_includes_inactive_products_with_availability(self):
        response = self.client.get(PRODUCT_LIST_URL)
        self.assertEqual(response.status_code, 200)
        products = {item["name"]: item for item in response.data["results"]}
        names = list(products)
        self.assertIn("Phone X", names)
        self.assertFalse(products["Hidden Item"]["is_active"])

    def test_product_detail(self):
        response = self.client.get(reverse("product-detail", args=[self.product.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["price"], "25000000")
        self.assertEqual(
            sorted(response.data["category_names"]), ["Electronics", "Home & Kitchen"]
        )
        self.assertEqual(
            sorted(response.data["subcategory_names"]), ["Blenders", "Mobile Phones"]
        )

    def test_product_detail_image_url_is_absolute(self):
        self.product.image = "products/phone.jpg"
        self.product.save(update_fields=["image"])

        response = self.client.get(reverse("product-detail", args=[self.product.pk]))

        self.assertTrue(response.data["image"].startswith("http://testserver/"))

    def test_category_filter_matches_any_category(self):
        electronics = self.client.get(
            PRODUCT_LIST_URL, {"category": self.electronics.pk}
        )
        self.assertEqual(electronics.data["count"], 2)
        self.assertEqual(
            {item["name"] for item in electronics.data["results"]},
            {"Phone X", "Hidden Item"},
        )
        home = self.client.get(PRODUCT_LIST_URL, {"category": self.home.pk})
        self.assertEqual(home.data["count"], 1)
        self.assertEqual(home.data["results"][0]["name"], "Phone X")

    def test_subcategory_filter_matches_any_subcategory(self):
        for subcategory in (self.phones, self.blenders):
            response = self.client.get(PRODUCT_LIST_URL, {"subcategory": subcategory.pk})
            self.assertEqual(response.data["count"], 1)

    def test_subcategory_filter_lists_active_products_before_inactive(self):
        # Newer than "Phone X", but unavailable: availability wins over recency
        # so a sellable product is never pushed below a retired one.
        retired = Product.objects.create(name="Retired Phone", price=1000, is_active=False)
        retired.subcategories.add(self.phones)

        response = self.client.get(PRODUCT_LIST_URL, {"subcategory": self.phones.pk})

        self.assertEqual(
            [(item["name"], item["is_active"]) for item in response.data["results"]],
            [("Phone X", True), ("Retired Phone", False)],
        )

    def test_subcategory_filter_keeps_newest_first_within_each_group(self):
        for name, is_active in (("Old Draft", False), ("New Phone", True)):
            product = Product.objects.create(name=name, price=1000, is_active=is_active)
            product.subcategories.add(self.phones)

        response = self.client.get(PRODUCT_LIST_URL, {"subcategory": self.phones.pk})

        self.assertEqual(
            [item["name"] for item in response.data["results"]],
            ["New Phone", "Phone X", "Old Draft"],
        )

    def test_every_product_listing_lists_active_products_before_inactive(self):
        # Availability-first is not specific to ?subcategory=: plain,
        # category-filtered, and search listings follow the same rule. An
        # unavailable product stays visible but never outranks a sellable one.
        retired = Product.objects.create(name="Retired Phone", price=1000, is_active=False)
        retired.categories.add(self.electronics)
        retired.subcategories.add(self.phones)

        shapes = (
            ("plain", {}),
            ("category", {"category": self.electronics.pk}),
            ("subcategory", {"subcategory": self.phones.pk}),
            ("search", {"q": "phone"}),
        )
        for listing, params in shapes:
            with self.subTest(listing=listing):
                results = self.client.get(PRODUCT_LIST_URL, params).data["results"]
                availability = [item["is_active"] for item in results]
                self.assertEqual(availability, sorted(availability, reverse=True))
                self.assertTrue(availability[0])
                self.assertFalse(availability[-1])

    def test_subcategory_filter_ignores_unassigned_subcategory(self):
        # "Audio" exists but is not assigned to the product.
        response = self.client.get(PRODUCT_LIST_URL, {"subcategory": self.audio.pk})
        self.assertEqual(response.data["count"], 0)

    def test_non_numeric_filters_match_nothing(self):
        for parameter in ("category", "subcategory"):
            with self.subTest(parameter=parameter):
                response = self.client.get(PRODUCT_LIST_URL, {parameter: "not-an-id"})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.data["count"], 0)

        response = self.client.get(SUBCATEGORY_LIST_URL, {"category": "not-an-id"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, [])

    def test_unrelated_category_returns_nothing(self):
        other = Category.objects.create(name="Fashion")
        response = self.client.get(PRODUCT_LIST_URL, {"category": other.pk})
        self.assertEqual(response.data["count"], 0)

    def test_product_filter_and_search(self):
        Product.objects.create(name="Laptop Pro", price=50000000)
        response = self.client.get(PRODUCT_LIST_URL, {"q": "laptop"})
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["name"], "Laptop Pro")

    def test_search_matches_description_case_insensitively_and_partially(self):
        Product.objects.create(
            name="Travel Mug", description="Insulated kitchen companion", price=5000
        )
        response = self.client.get(PRODUCT_LIST_URL, {"q": " KITCHEN "})
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["name"], "Travel Mug")

    def test_search_includes_inactive_products_with_availability(self):
        Product.objects.create(
            name="Hidden Laptop", description="private laptop", price=5000, is_active=False
        )
        response = self.client.get(PRODUCT_LIST_URL, {"q": "laptop"})
        self.assertEqual(response.data["count"], 1)
        self.assertFalse(response.data["results"][0]["is_active"])

    def test_search_combines_with_category_filter(self):
        laptop = Product.objects.create(name="Laptop Pro", price=50000000)
        laptop.categories.add(self.home)
        response = self.client.get(
            PRODUCT_LIST_URL, {"q": "laptop", "category": self.home.pk}
        )
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["name"], "Laptop Pro")

    def test_blank_search_returns_unfiltered_products(self):
        response = self.client.get(PRODUCT_LIST_URL, {"q": "   "})
        self.assertEqual(response.data["count"], 2)

    def test_category_list_includes_subcategories(self):
        response = self.client.get(CATEGORY_LIST_URL)
        self.assertEqual(response.status_code, 200)
        # "Electronics" sorts before "Home & Kitchen".
        subs = response.data["results"][0]["subcategories"]
        self.assertEqual(
            sorted(sub["name"] for sub in subs), ["Audio", "Mobile Phones"]
        )

    def test_category_subcategories_action(self):
        Subcategory.objects.bulk_create(
            [
                Subcategory(category=self.electronics, name=f"Accessory {index}")
                for index in range(21)
            ]
        )
        url = reverse("category-subcategories", args=[self.electronics.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertIsInstance(response.data, list)
        self.assertEqual(len(response.data), 23)

    def test_subcategory_filter_by_category(self):
        Subcategory.objects.bulk_create(
            [
                Subcategory(category=self.electronics, name=f"Accessory {index}")
                for index in range(21)
            ]
        )
        response = self.client.get(SUBCATEGORY_LIST_URL, {"category": self.electronics.pk})
        self.assertIsInstance(response.data, list)
        self.assertEqual(len(response.data), 23)

    def test_validate_rejects_foreign_subcategory(self):
        fashion = Category.objects.create(name="Fashion")
        scarves = Subcategory.objects.create(category=fashion, name="Scarves")
        with self.assertRaises(ValidationError):
            self.product.validate_subcategories([self.electronics, self.home], [scarves])

    def test_validate_accepts_valid_subcategories(self):
        self.product.validate_subcategories(
            [self.electronics, self.home], [self.phones, self.blenders]
        )

    def test_clean_rejects_foreign_subcategory_on_saved_instance(self):
        fashion = Category.objects.create(name="Fashion")
        scarves = Subcategory.objects.create(category=fashion, name="Scarves")
        self.product.subcategories.add(scarves)
        with self.assertRaises(ValidationError):
            self.product.clean()


class BestSellerApiTests(TestCase):
    def setUp(self):
        self.category = Category.objects.create(name="Electronics")
        self.phone = Product.objects.create(name="Phone X", price=1000)
        self.phone.categories.add(self.category)
        self.laptop = Product.objects.create(name="Laptop Pro", price=2000)
        self.laptop.categories.add(self.category)
        self.headphones = Product.objects.create(name="Headphones Z", price=3000)
        self.headphones.categories.add(self.category)
        self.inactive = Product.objects.create(
            name="Hidden Item", price=4000, is_active=False
        )
        self.inactive.categories.add(self.category)

    def test_best_seller_list_is_public_and_ordered_by_position(self):
        BestSeller.objects.create(product=self.laptop, position=1)
        BestSeller.objects.create(product=self.phone, position=0)
        response = self.client.get(BEST_SELLER_URL)
        self.assertEqual(response.status_code, 200)
        # Unpaginated: the response is a plain list of product objects...
        self.assertIsInstance(response.data, list)
        # ...ordered by position (lower first), regardless of insertion order.
        self.assertEqual(
            [item["name"] for item in response.data], ["Phone X", "Laptop Pro"]
        )

    def test_inactive_best_seller_is_exposed_as_unavailable(self):
        BestSeller.objects.create(product=self.inactive, position=0)
        response = self.client.get(BEST_SELLER_URL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data[0]["name"], "Hidden Item")
        self.assertFalse(response.data[0]["is_active"])

    def test_curated_products_only(self):
        BestSeller.objects.create(product=self.phone, position=0)
        response = self.client.get(BEST_SELLER_URL)
        self.assertEqual([item["name"] for item in response.data], ["Phone X"])

    def test_product_cannot_be_added_twice(self):
        BestSeller.objects.create(product=self.phone, position=0)
        with self.assertRaises(IntegrityError):
            BestSeller.objects.create(product=self.phone, position=1)


class ProductSlugTests(TestCase):
    """Products get a unique slug generated from their name."""

    def test_slug_is_generated_from_name(self):
        product = Product.objects.create(name="Phone X", price=1000)
        self.assertEqual(product.slug, "phone-x")

    def test_duplicate_names_get_unique_slugs(self):
        first = Product.objects.create(name="Phone X", price=1000)
        second = Product.objects.create(name="Phone X", price=2000)
        self.assertEqual(first.slug, "phone-x")
        self.assertEqual(second.slug, "phone-x-2")

    def test_product_detail_exposes_slug(self):
        product = Product.objects.create(name="Phone X", price=1000)
        response = self.client.get(reverse("product-detail", args=[product.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["slug"], "phone-x")


class SubcategorySlugTests(TestCase):
    """Subcategory slugs are unique within their category."""

    def setUp(self):
        self.electronics = Category.objects.create(name="Electronics")
        self.home = Category.objects.create(name="Home & Kitchen")

    def test_slug_is_generated_from_name(self):
        subcategory = Subcategory.objects.create(
            category=self.electronics, name="Mobile Phones"
        )
        self.assertEqual(subcategory.slug, "mobile-phones")

    def test_same_name_in_different_categories_keeps_the_same_slug(self):
        first = Subcategory.objects.create(category=self.electronics, name="Audio")
        second = Subcategory.objects.create(category=self.home, name="Audio")
        self.assertEqual(first.slug, "audio")
        self.assertEqual(second.slug, "audio")

    def test_slug_collision_within_category_gets_suffix(self):
        first = Subcategory.objects.create(category=self.electronics, name="Audio")
        second = Subcategory.objects.create(category=self.electronics, name="AUDIO")
        self.assertEqual(first.slug, "audio")
        self.assertEqual(second.slug, "audio-2")

    def test_bulk_create_generates_slugs(self):
        Subcategory.objects.bulk_create(
            [
                Subcategory(category=self.electronics, name=f"Accessory {index}")
                for index in range(3)
            ]
        )
        slugs = list(
            Subcategory.objects.filter(category=self.electronics).values_list(
                "slug", flat=True
            )
        )
        self.assertEqual(sorted(slugs), ["accessory-0", "accessory-1", "accessory-2"])


class AdminSlugTests(TestCase):
    def setUp(self):
        self.category = Category.objects.create(name="Electronics")

    def test_product_admin_can_set_slug(self):
        form = ProductAdminForm(
            data={
                "name": "Phone X",
                "slug": "custom-phone",
                "description": "",
                "price": "1000",
                "image": "",
                "categories": [],
                "subcategories": [],
                "is_active": "on",
            }
        )

        self.assertIn("slug", form.fields)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().slug, "custom-phone")

    def test_subcategory_admin_can_set_slug(self):
        request = RequestFactory().get("/admin/")
        request.user = Mock()
        request.user.has_perm.return_value = True
        form_class = admin.site._registry[Subcategory].get_form(request)
        form = form_class(
            data={
                "name": "Audio",
                "slug": "custom-audio",
                "category": self.category.pk,
                "is_active": "on",
            }
        )

        self.assertIn("slug", form.fields)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().slug, "custom-audio")

    def test_subcategory_admin_selects_shared_attributes(self):
        """Attributes live in their own admin section; subcategories select
        the shared attributes that apply to them."""
        attribute = ProductAttribute.objects.create(
            key="color",
            name="Color",
            input_type=ProductAttribute.INPUT_SELECT,
        )
        subcategory_admin = admin.site._registry[Subcategory]
        self.assertIn("attributes", subcategory_admin.filter_horizontal)

        attribute_admin = admin.site._registry[ProductAttribute]
        self.assertEqual(attribute_admin.inlines[0].model, AttributeChoice)
        self.assertNotIn("subcategory", attribute_admin.list_display)

        subcategory = Subcategory.objects.create(
            category=self.category, name="Mobile Phones"
        )
        subcategory.attributes.add(attribute)
        self.assertEqual(list(subcategory.attributes.all()), [attribute])
        self.assertEqual(list(attribute.subcategories.all()), [subcategory])


class SubcategoryDetailProductsTests(TestCase):
    """GET /subcategories/{id}/ embeds the subcategory's active products."""

    def setUp(self):
        self.category = Category.objects.create(name="Electronics")
        self.phones = Subcategory.objects.create(
            category=self.category, name="Mobile Phones"
        )
        self.phone = Product.objects.create(name="Phone X", price=25000000)
        self.phone.categories.add(self.category)
        self.phone.subcategories.add(self.phones)
        self.hidden = Product.objects.create(name="Hidden", price=1000, is_active=False)
        self.hidden.subcategories.add(self.phones)

    def test_detail_embeds_inactive_products_with_availability(self):
        response = self.client.get(reverse("subcategory-detail", args=[self.phones.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["slug"], "mobile-phones")
        products = {item["name"]: item for item in response.data["products"]}
        self.assertFalse(products["Hidden"]["is_active"])

    def test_detail_embeds_active_products_before_inactive(self):
        # Created after "Hidden", so newest-first ordering also holds inside the
        # unavailable group: availability wins, recency orders within it.
        retired = Product.objects.create(name="Retired", price=1000, is_active=False)
        retired.subcategories.add(self.phones)

        response = self.client.get(reverse("subcategory-detail", args=[self.phones.pk]))

        self.assertEqual(
            [(item["name"], item["is_active"]) for item in response.data["products"]],
            [("Phone X", True), ("Retired", False), ("Hidden", False)],
        )

    def test_embedded_product_carries_core_fields(self):
        response = self.client.get(reverse("subcategory-detail", args=[self.phones.pk]))
        product = next(
            item for item in response.data["products"] if item["name"] == "Phone X"
        )
        self.assertEqual(product["slug"], "phone-x")
        self.assertEqual(product["price"], "25000000")

    def test_list_does_not_embed_products(self):
        response = self.client.get(SUBCATEGORY_LIST_URL)
        self.assertEqual(response.status_code, 200)
        for item in response.data:
            self.assertNotIn("products", item)


class SubcategoryDetailOptionsTests(TestCase):
    """GET /subcategories/{id}/ exposes the subcategory's active attributes
    once as a top-level `options` array, shared by all its products."""

    def setUp(self):
        self.category = Category.objects.create(name="Auto")
        self.mats = Subcategory.objects.create(
            category=self.category, name="Floor Mats"
        )
        self.product = Product.objects.create(name="Mat X", price=1000000)
        self.product.categories.add(self.category)
        self.product.subcategories.add(self.mats)

        self.car_type = ProductAttribute.objects.create(
            key="car_type",
            name="نوع خودرو",
            input_type=ProductAttribute.INPUT_SELECT,
            is_required=True,
        )
        AttributeChoice.objects.create(
            attribute=self.car_type, key="sedan", label="سواری", price_delta=0
        )
        AttributeChoice.objects.create(
            attribute=self.car_type, key="offroad", label="آفرود", price_delta=200000
        )
        self.car_model = ProductAttribute.objects.create(
            key="car_model",
            name="مدل خودرو",
            input_type=ProductAttribute.INPUT_TEXT,
            is_required=True,
        )
        self.hidden = ProductAttribute.objects.create(
            key="legacy",
            name="Legacy",
            input_type=ProductAttribute.INPUT_TEXT,
            is_active=False,
        )
        self.mats.attributes.add(self.car_type, self.car_model, self.hidden)

    def test_detail_returns_options_next_to_products(self):
        response = self.client.get(reverse("subcategory-detail", args=[self.mats.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertIn("options", response.data)
        self.assertIn("products", response.data)

    def test_options_include_select_and_text_attributes_only_active(self):
        response = self.client.get(reverse("subcategory-detail", args=[self.mats.pk]))
        options = {option["key"]: option for option in response.data["options"]}
        self.assertEqual(set(options), {"car_type", "car_model"})

        car_type = options["car_type"]
        self.assertEqual(car_type["type"], "select")
        self.assertTrue(car_type["required"])
        self.assertNotIn("price_delta", car_type)
        self.assertEqual(
            [(choice["key"], choice["price_delta"]) for choice in car_type["choices"]],
            [("sedan", "0"), ("offroad", "200000")],
        )

        car_model = options["car_model"]
        self.assertEqual(car_model["type"], "text")
        self.assertEqual(car_model["price_delta"], "0")
        self.assertNotIn("choices", car_model)

    def test_options_shape_matches_product_detail(self):
        sub_response = self.client.get(reverse("subcategory-detail", args=[self.mats.pk]))
        detail_response = self.client.get(
            reverse("product-detail", args=[self.product.pk]),
            {"subcategory": self.mats.pk},
        )
        sub_options = {o["key"]: o for o in sub_response.data["options"]}
        detail_options = {o["key"]: o for o in detail_response.data["options"]}
        self.assertEqual(sub_options, detail_options)

    def test_list_does_not_embed_options(self):
        response = self.client.get(SUBCATEGORY_LIST_URL)
        self.assertEqual(response.status_code, 200)
        for item in response.data:
            self.assertNotIn("options", item)



class ProductPaginationTests(TestCase):
    """GET /products/ pages with a fixed size of 8 and stable ordering."""

    def setUp(self):
        self.category = Category.objects.create(name="Catalog")
        self.subcategory = Subcategory.objects.create(category=self.category, name="Mats")
        for index in range(10):
            product = Product.objects.create(name=f"Product {index:02d}", price=1000 + index)
            product.categories.add(self.category)
            product.subcategories.add(self.subcategory)

    def test_page_contains_at_most_eight_products(self):
        response = self.client.get(PRODUCT_LIST_URL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 10)
        self.assertEqual(len(response.data["results"]), 8)
        self.assertIsNotNone(response.data["next"])
        self.assertIsNone(response.data["previous"])

    def test_last_page_next_is_null(self):
        response = self.client.get(PRODUCT_LIST_URL, {"page": 2})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["results"]), 2)
        self.assertIsNone(response.data["next"])
        self.assertIsNotNone(response.data["previous"])

    def test_page_size_cannot_be_overridden_by_clients(self):
        response = self.client.get(PRODUCT_LIST_URL, {"page_size": 2})
        self.assertEqual(len(response.data["results"]), 8)

    def test_pages_are_stable_and_distinct(self):
        first = self.client.get(PRODUCT_LIST_URL, {"page": 1}).data["results"]
        second = self.client.get(PRODUCT_LIST_URL, {"page": 2}).data["results"]
        first_ids = [item["id"] for item in first]
        second_ids = [item["id"] for item in second]
        self.assertEqual(len(set(first_ids + second_ids)), 10)
        again = self.client.get(PRODUCT_LIST_URL, {"page": 1}).data["results"]
        self.assertEqual(first_ids, [item["id"] for item in again])

    def test_next_url_preserves_subcategory_filter(self):
        response = self.client.get(PRODUCT_LIST_URL, {"subcategory": self.subcategory.pk})
        self.assertIn(f"subcategory={self.subcategory.pk}", response.data["next"])

    def test_subcategory_filter_stays_active_on_page_two(self):
        response = self.client.get(
            PRODUCT_LIST_URL, {"subcategory": self.subcategory.pk, "page": 2}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["results"]), 2)
        for item in response.data["results"]:
            self.assertIn(self.subcategory.pk, item["subcategories"])


class ProductOptionTests(TestCase):
    """GET /products/{id}/ exposes the reference subcategory's attributes."""

    def setUp(self):
        self.category = Category.objects.create(name="Auto")
        self.mats = Subcategory.objects.create(category=self.category, name="Floor Mats")
        self.covers = Subcategory.objects.create(category=self.category, name="Covers")
        self.product = Product.objects.create(name="Mat X", price=1000000)
        self.product.categories.add(self.category)
        self.product.subcategories.add(self.mats, self.covers)

        self.car_type = ProductAttribute.objects.create(
            key="car_type",
            name="نوع خودرو",
            input_type=ProductAttribute.INPUT_SELECT,
            is_required=True,
        )
        self.sedan = AttributeChoice.objects.create(
            attribute=self.car_type, key="sedan", label="سواری", price_delta=0
        )
        self.offroad = AttributeChoice.objects.create(
            attribute=self.car_type, key="offroad", label="آفرود", price_delta=200000
        )
        self.car_model = ProductAttribute.objects.create(
            key="car_model",
            name="مدل خودرو",
            input_type=ProductAttribute.INPUT_TEXT,
            is_required=True,
        )
        self.piece_count = ProductAttribute.objects.create(
            key="piece_count",
            name="تعداد تکه",
            input_type=ProductAttribute.INPUT_SELECT,
            is_required=False,
        )
        AttributeChoice.objects.create(
            attribute=self.piece_count, key="two_piece", label="۲ تکه", price_delta=0
        )
        self.hidden = ProductAttribute.objects.create(
            key="legacy",
            name="Legacy",
            input_type=ProductAttribute.INPUT_TEXT,
            is_active=False,
        )
        # Attributes are standalone rows; the subcategory selects the ones
        # whose options apply to its products.
        self.mats.attributes.add(
            self.car_type, self.car_model, self.piece_count, self.hidden
        )

    def _detail(self, **params):
        return self.client.get(reverse("product-detail", args=[self.product.pk]), params)

    def test_options_include_select_and_text_attributes_together(self):
        response = self._detail(subcategory=self.mats.pk)
        self.assertEqual(response.status_code, 200)
        options = {option["key"]: option for option in response.data["options"]}
        self.assertEqual(set(options), {"car_type", "car_model", "piece_count"})

        car_type = options["car_type"]
        self.assertEqual(car_type["type"], "select")
        self.assertTrue(car_type["required"])
        self.assertNotIn("price_delta", car_type)
        self.assertNotIn("id", car_type)
        self.assertEqual(
            [(choice["key"], choice["price_delta"]) for choice in car_type["choices"]],
            [("sedan", "0"), ("offroad", "200000")],
        )
        for choice in car_type["choices"]:
            self.assertNotIn("id", choice)

        car_model = options["car_model"]
        self.assertEqual(car_model["type"], "text")
        self.assertTrue(car_model["required"])
        self.assertEqual(car_model["price_delta"], "0")
        self.assertNotIn("choices", car_model)
        self.assertNotIn("id", car_model)

        self.assertFalse(options["piece_count"]["required"])

    def test_inactive_attributes_are_not_returned(self):
        response = self._detail(subcategory=self.mats.pk)
        keys = [option["key"] for option in response.data["options"]]
        self.assertNotIn("legacy", keys)

    def test_explicit_reference_subcategory_is_used(self):
        response = self._detail(subcategory=self.covers.pk)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["options"], [])

    def test_foreign_subcategory_is_rejected(self):
        foreign = Subcategory.objects.create(category=self.category, name="Other")
        response = self._detail(subcategory=foreign.pk)
        self.assertEqual(response.status_code, 400)
        self.assertIn("subcategory", response.data)

    def test_invalid_subcategory_value_is_rejected(self):
        response = self._detail(subcategory="abc")
        self.assertEqual(response.status_code, 400)
        self.assertIn("subcategory", response.data)

    def test_shared_attribute_applies_to_every_selecting_subcategory(self):
        """One attribute definition serves several subcategories without
        being redefined: it appears in each selecting subcategory's options."""
        self.covers.attributes.add(self.car_type)
        mats_keys = {
            option["key"]
            for option in self._detail(subcategory=self.mats.pk).data["options"]
        }
        covers_keys = {
            option["key"]
            for option in self._detail(subcategory=self.covers.pk).data["options"]
        }
        self.assertIn("car_type", mats_keys)
        self.assertIn("car_type", covers_keys)
        # car_model is selected on mats only.
        self.assertIn("car_model", mats_keys)
        self.assertNotIn("car_model", covers_keys)


class ProductListOptionsTests(TestCase):
    """GET /products/?subcategory=<id> carries a top-level `options` array.

    Options belong to the subcategory, not to individual products, so they
    are returned once next to the paginated products instead of inside every
    product; without the ?subcategory= filter the response keeps its
    original shape.
    """

    def setUp(self):
        self.category = Category.objects.create(name="Auto")
        self.mats = Subcategory.objects.create(category=self.category, name="Floor Mats")
        self.retired = Subcategory.objects.create(
            category=self.category, name="Retired", is_active=False
        )
        self.product = Product.objects.create(name="Mat X", price=1000000)
        self.product.categories.add(self.category)
        self.product.subcategories.add(self.mats)
        for index in range(1, 4):
            product = Product.objects.create(name=f"Mat {index:02d}", price=1000000 + index)
            product.categories.add(self.category)
            product.subcategories.add(self.mats)

        self.car_type = ProductAttribute.objects.create(
            key="car_type",
            name="نوع خودرو",
            input_type=ProductAttribute.INPUT_SELECT,
            is_required=True,
        )
        AttributeChoice.objects.create(
            attribute=self.car_type, key="sedan", label="سواری", price_delta=0
        )
        AttributeChoice.objects.create(
            attribute=self.car_type, key="offroad", label="آفرود", price_delta=200000
        )
        self.car_model = ProductAttribute.objects.create(
            key="car_model",
            name="مدل خودرو",
            input_type=ProductAttribute.INPUT_TEXT,
            is_required=True,
        )
        self.hidden = ProductAttribute.objects.create(
            key="legacy",
            name="Legacy",
            input_type=ProductAttribute.INPUT_TEXT,
            is_active=False,
        )
        # Attributes are standalone rows; the subcategory selects the ones
        # whose options apply to its products.
        self.mats.attributes.add(self.car_type, self.car_model, self.hidden)

    def test_subcategory_filter_adds_top_level_options(self):
        response = self.client.get(PRODUCT_LIST_URL, {"subcategory": self.mats.pk})
        self.assertEqual(response.status_code, 200)
        # The pagination envelope is preserved; options sit next to results.
        self.assertEqual(
            set(response.data), {"count", "next", "previous", "results", "options"}
        )
        self.assertEqual(response.data["count"], 4)
        self.assertEqual(len(response.data["results"]), 4)

        options = {option["key"]: option for option in response.data["options"]}
        self.assertEqual(set(options), {"car_type", "car_model"})

        car_type = options["car_type"]
        self.assertEqual(car_type["type"], "select")
        self.assertTrue(car_type["required"])
        self.assertNotIn("price_delta", car_type)
        self.assertEqual(
            [(choice["key"], choice["price_delta"]) for choice in car_type["choices"]],
            [("sedan", "0"), ("offroad", "200000")],
        )

        car_model = options["car_model"]
        self.assertEqual(car_model["type"], "text")
        self.assertEqual(car_model["price_delta"], "0")
        self.assertNotIn("choices", car_model)

    def test_list_options_match_product_detail_options(self):
        list_response = self.client.get(PRODUCT_LIST_URL, {"subcategory": self.mats.pk})
        detail_response = self.client.get(
            reverse("product-detail", args=[self.product.pk]),
            {"subcategory": self.mats.pk},
        )
        self.assertEqual(list_response.data["options"], detail_response.data["options"])

    def test_products_do_not_embed_options(self):
        response = self.client.get(PRODUCT_LIST_URL, {"subcategory": self.mats.pk})
        for item in response.data["results"]:
            self.assertNotIn("options", item)

    def test_inactive_attributes_are_not_returned(self):
        response = self.client.get(PRODUCT_LIST_URL, {"subcategory": self.mats.pk})
        keys = [option["key"] for option in response.data["options"]]
        self.assertNotIn("legacy", keys)

    def test_without_subcategory_there_is_no_options_key(self):
        response = self.client.get(PRODUCT_LIST_URL)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("options", response.data)

    def test_search_without_subcategory_has_no_options_key(self):
        response = self.client.get(PRODUCT_LIST_URL, {"q": "Mat"})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("options", response.data)

    def test_blank_subcategory_param_has_no_options_key(self):
        response = self.client.get(PRODUCT_LIST_URL, {"subcategory": ""})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("options", response.data)

    def test_unknown_subcategory_returns_empty_options(self):
        response = self.client.get(
            PRODUCT_LIST_URL, {"subcategory": self.mats.pk + 100}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["options"], [])

    def test_non_numeric_subcategory_returns_empty_options(self):
        response = self.client.get(PRODUCT_LIST_URL, {"subcategory": "abc"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["options"], [])

    def test_inactive_subcategory_returns_empty_options(self):
        response = self.client.get(PRODUCT_LIST_URL, {"subcategory": self.retired.pk})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["options"], [])


class ProductAdminEntryConvenienceTests(TestCase):
    """Staff shortcuts for entering many products: adding from a subcategory,
    duplicating a product, and grouped Toman amounts."""

    def setUp(self):
        self.category = Category.objects.create(name="Auto")
        self.mats = Subcategory.objects.create(category=self.category, name="Floor Mats")
        self.product = Product.objects.create(
            name="Mat X", description="A floor mat", price=1500000
        )
        self.product.categories.add(self.category)
        self.product.subcategories.add(self.mats)
        superuser = User.objects.create_superuser(
            phone_number="09121111111", password="admin-pass-123"
        )
        self.client.force_login(superuser)

    def test_subcategory_list_links_to_a_prefilled_add_form(self):
        response = self.client.get(reverse("admin:products_subcategory_changelist"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            f'{reverse("admin:products_product_add")}?categories={self.category.pk}'
            f"&subcategories={self.mats.pk}",
        )

    def test_add_form_prefills_category_and_subcategory_from_the_url(self):
        response = self.client.get(
            reverse("admin:products_product_add"),
            {"categories": self.category.pk, "subcategories": self.mats.pk},
        )

        self.assertEqual(response.status_code, 200)
        # Django fills many-to-many fields from the query string, and
        # "Save and add another" keeps it, so the next blank form stays
        # pre-selected with the same category and subcategory.
        form = response.context["adminform"].form
        self.assertEqual(form["categories"].value(), [str(self.category.pk)])
        self.assertEqual(form["subcategories"].value(), [str(self.mats.pk)])

    def test_add_form_saves_a_grouped_price(self):
        response = self.client.post(
            reverse("admin:products_product_add"),
            {
                "name": "Mat Y",
                "slug": "",
                "description": "",
                "price": "1,500,000",
                "categories": [self.category.pk],
                "subcategories": [self.mats.pk],
                "is_active": "on",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(Product.objects.get(name="Mat Y").price, Decimal("1500000"))

    def test_change_form_shows_the_price_with_grouping(self):
        response = self.client.get(
            reverse("admin:products_product_change", args=[self.product.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'value="1,500,000"')

    def test_changelist_price_editor_shows_and_saves_grouping(self):
        changelist_url = reverse("admin:products_product_changelist")
        self.assertContains(self.client.get(changelist_url), 'value="1,500,000"')

        response = self.client.post(
            changelist_url,
            {
                "form-TOTAL_FORMS": "1",
                "form-INITIAL_FORMS": "1",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "form-0-id": str(self.product.pk),
                "form-0-price": "2,750,000",
                "_save": "Save",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.product.refresh_from_db()
        self.assertEqual(self.product.price, Decimal("2750000"))

    def test_duplicate_action_copies_the_product_as_an_inactive_draft(self):
        response = self.client.post(
            reverse("admin:products_product_changelist"),
            {
                "action": "duplicate_selected",
                "_selected_action": [str(self.product.pk)],
                "index": "0",
            },
        )

        self.assertEqual(response.status_code, 302)
        copy = Product.objects.get(name=f"Mat X{DUPLICATE_SUFFIX}")
        self.assertEqual(copy.price, self.product.price)
        self.assertEqual(copy.description, self.product.description)
        self.assertEqual(list(copy.categories.all()), [self.category])
        self.assertEqual(list(copy.subcategories.all()), [self.mats])
        self.assertFalse(copy.is_active)
        self.assertNotEqual(copy.slug, self.product.slug)
        self.assertEqual(copy.slug, "mat-x-copy")


class ProductAdminFormFieldTests(SimpleTestCase):
    """The admin fields are wired without touching the database."""

    def _request(self):
        request = RequestFactory().get("/admin/products/product/")
        request.user = Mock(is_superuser=True, is_staff=True, is_active=True)
        request.user.has_perm.return_value = True
        return request

    def test_change_form_price_groups_digits(self):
        form_class = admin.site._registry[Product].get_form(self._request())

        field = form_class.base_fields["price"]

        self.assertIsInstance(field, ThousandsDecimalField)
        self.assertEqual(field.widget.format_value(Decimal("1500000")), "1,500,000")

    def test_changelist_price_editor_groups_digits(self):
        # The list_editable column is built from the same admin overrides.
        form_class = admin.site._registry[Product].get_changelist_form(self._request())

        field = form_class.base_fields["price"]

        self.assertIsInstance(field, ThousandsDecimalField)
        self.assertEqual(field.widget.format_value(Decimal("1500000")), "1,500,000")
