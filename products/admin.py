from django import forms
from django.contrib import admin
from django.db import models
from django.urls import reverse
from django.utils.html import format_html

from config.forms import ThousandsDecimalField, ThousandsSeparatorInput
from products.models import (
    AttributeChoice,
    BestSeller,
    Category,
    Product,
    ProductAttribute,
    Subcategory,
)


class SubcategoryInline(admin.TabularInline):
    model = Subcategory
    extra = 1


class ProductAdminForm(forms.ModelForm):
    """Validates the (M2M) category/subcategory assignments at form time,
    because model-level M2M validation cannot run on unsaved instances (the
    M2M values live in the form, not on the instance yet)."""

    class Meta:
        model = Product
        fields = "__all__"

    def clean(self):
        cleaned_data = super().clean()
        self.instance.validate_subcategories(
            cleaned_data.get("categories") or (),
            cleaned_data.get("subcategories") or (),
        )
        return cleaned_data


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "is_active", "created_at")
    list_filter = ("is_active",)
    search_fields = ("name",)
    inlines = [SubcategoryInline]


@admin.register(Subcategory)
class SubcategoryAdmin(admin.ModelAdmin):
    """Subcategories select the shared attributes that apply to them."""

    fields = ("category", "name", "slug", "is_active", "attributes")
    list_display = ("name", "category", "add_product", "is_active", "created_at")
    list_filter = ("category", "is_active")
    search_fields = ("name",)
    list_select_related = ("category",)
    filter_horizontal = ("attributes",)

    @admin.display(description="")
    def add_product(self, obj):
        """Open the product add form with this row already selected.

        Django pre-fills many-to-many fields from the query string (see
        ``ModelAdmin.get_changeform_initial_data``) and "Save and add another"
        keeps it, so a batch of products is added without re-picking the
        category and subcategory for every single one.
        """
        return format_html(
            '<a href="{}?categories={}&subcategories={}">Add product</a>',
            reverse("admin:products_product_add"),
            obj.category_id,
            obj.pk,
        )


DUPLICATE_SUFFIX = " (copy)"


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    form = ProductAdminForm
    # Toman amounts are rendered with grouping (1,500,000) both on the form
    # and in the list_editable price cells.
    formfield_overrides = {
        models.DecimalField: {
            "form_class": ThousandsDecimalField,
            "widget": ThousandsSeparatorInput,
        },
    }
    fields = (
        "name",
        "slug",
        "description",
        "price",
        "image",
        "categories",
        "subcategories",
        "is_active",
        "created_at",
        "updated_at",
    )
    list_display = ("name", "price", "categories_summary", "is_active", "created_at")
    list_filter = ("is_active",)
    search_fields = ("name", "description")
    list_editable = ("price", "is_active")
    readonly_fields = ("created_at", "updated_at")
    filter_horizontal = ("categories", "subcategories")
    actions = ("deactivate_selected", "duplicate_selected")

    @admin.action(description="Deactivate selected products")
    def deactivate_selected(self, request, queryset):
        """Soft-delete: hide products from the storefront without deleting them.

        Deleting a product also works now (order-item links are SET_NULL), but
        deactivation keeps the row for reporting while making it unsellable.
        """
        updated = queryset.update(is_active=False)
        self.message_user(request, f"{updated} product(s) deactivated.")

    @admin.action(description="Duplicate selected products")
    def duplicate_selected(self, request, queryset):
        """Copy products as inactive drafts with a fresh slug.

        The copy keeps the description, price, image reference, categories and
        subcategories, so a near-identical product is adjusted instead of being
        re-entered from scratch. Copies start inactive so a draft never goes
        live by accident, and their (empty) slug is regenerated uniquely by
        AutoSlugField - reusing the original slug would violate the unique
        constraint.
        """
        duplicated = 0
        for product in queryset.prefetch_related("categories", "subcategories"):
            copy = Product.objects.create(
                name=f"{product.name}{DUPLICATE_SUFFIX}",
                description=product.description,
                price=product.price,
                image=product.image,  # same file, no second upload
                is_active=False,
            )
            copy.categories.set(product.categories.all())
            copy.subcategories.set(product.subcategories.all())
            duplicated += 1
        self.message_user(
            request, f"{duplicated} product(s) duplicated as inactive drafts."
        )

    @admin.display(description="Categories")
    def categories_summary(self, obj):
        return ", ".join(category.name for category in obj.categories.all())

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("categories")


@admin.register(BestSeller)
class BestSellerAdmin(admin.ModelAdmin):
    """Curated 'Best Sellers' showcase: staff pick existing products and
    order them by typing a position number (lower shows first)."""

    list_display = ("product", "position", "created_at")
    list_editable = ("position",)
    list_display_links = ("product",)
    autocomplete_fields = ("product",)
    ordering = ("position", "-created_at")
    list_select_related = ("product",)


class AttributeChoiceInline(admin.TabularInline):
    """Choices of one attribute: key, label, and the admin-set price delta."""

    model = AttributeChoice
    extra = 1
    # The price delta is a Toman amount too: show it with grouping.
    formfield_overrides = {
        models.DecimalField: {
            "form_class": ThousandsDecimalField,
            "widget": ThousandsSeparatorInput,
        },
    }


@admin.register(ProductAttribute)
class ProductAttributeAdmin(admin.ModelAdmin):
    """Shared product options, defined once in their own section: enable/
    disable, required flag, input type, their selectable choices, and the
    subcategories that selected the attribute."""

    list_display = ("key", "name", "input_type", "is_required", "is_active", "selected_by")
    list_filter = ("input_type", "is_required", "is_active")
    search_fields = ("key", "name")
    inlines = [AttributeChoiceInline]

    @admin.display(description="Selected by subcategories")
    def selected_by(self, obj):
        names = [subcategory.name for subcategory in obj.subcategories.all()]
        return ", ".join(names) if names else "-"

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("subcategories")
