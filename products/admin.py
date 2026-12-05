from django import forms
from django.contrib import admin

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
    list_display = ("name", "category", "is_active", "created_at")
    list_filter = ("category", "is_active")
    search_fields = ("name",)
    list_select_related = ("category",)
    filter_horizontal = ("attributes",)


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    form = ProductAdminForm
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
    actions = ("deactivate_selected",)

    @admin.action(description="Deactivate selected products")
    def deactivate_selected(self, request, queryset):
        """Soft-delete: hide products from the storefront without deleting them.

        Deleting a product also works now (order-item links are SET_NULL), but
        deactivation keeps the row for reporting while making it unsellable.
        """
        updated = queryset.update(is_active=False)
        self.message_user(request, f"{updated} product(s) deactivated.")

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
