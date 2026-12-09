import json
from datetime import datetime, timezone as dt_timezone
from django.test import TestCase, Client, override_settings
from django.contrib.auth.models import User
from django.urls import reverse
from django.utils import timezone
from store.models import Category, Product, Order, OrderItem, Profile, CartItem, ProductSize
from unittest.mock import patch, MagicMock
from store.forms import ProductForm, RegistrationForm, ProfileUpdateForm
from store.views import safe_referer, check_cart_has_shades, check_cart_has_test_bracelet, calculate_shipping_fee, is_kerala_pincode, determine_delivery_region

class CategorySlugTests(TestCase):
    def test_category_slug_collision_handling(self):
        # Distinct names that slugify to the same string 'rings'
        c1 = Category.objects.create(name="Rings", description="First")
        c2 = Category.objects.create(name="Rings!", description="Second")
        c3 = Category.objects.create(name="Rings?", description="Third")

        self.assertEqual(c1.slug, "rings")
        self.assertEqual(c2.slug, "rings-1")
        self.assertEqual(c3.slug, "rings-2")

class WhatsAppUrlTests(TestCase):
    def test_whatsapp_notification_phone_normalization(self):
        # 10 digits without country code
        o1 = Order.objects.create(
            full_name="Customer 1",
            phone_number="9876543210",
            shipping_address="Calicut, Kerala",
            total_price=999.00
        )
        self.assertIn("wa.me/919876543210", o1.whatsapp_notification_url)

        # 11 digits starting with 0
        o2 = Order.objects.create(
            full_name="Customer 2",
            phone_number="09876543210",
            shipping_address="Calicut, Kerala",
            total_price=999.00
        )
        self.assertIn("wa.me/919876543210", o2.whatsapp_notification_url)

class ProductFormValidationTests(TestCase):
    def setUp(self):
        self.category = Category.objects.create(name="Accessories")

    def test_price_must_be_positive(self):
        form = ProductForm(data={
            'category': self.category.id,
            'name': 'Invalid Price Item',
            'price': 0,
            'stock': 5
        })
        self.assertFalse(form.is_valid())
        self.assertIn('price', form.errors)

    def test_discount_price_must_be_less_than_price(self):
        form = ProductForm(data={
            'category': self.category.id,
            'name': 'Invalid Discount Item',
            'price': 500,
            'discount_price': 600,
            'stock': 5
        })
        self.assertFalse(form.is_valid())
        self.assertIn('discount_price', form.errors)

    def test_valid_product_form(self):
        form = ProductForm(data={
            'category': self.category.id,
            'name': 'Valid Ring',
            'price': 1000,
            'discount_price': 799,
            'stock': 10
        })
        self.assertTrue(form.is_valid())

class PaymentVerifyIdempotencyTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.category = Category.objects.create(name="Chains")
        self.product = Product.objects.create(
            category=self.category,
            name="Cuban Chain",
            price=1200.00,
            stock=10
        )
        self.order = Order.objects.create(
            full_name="Arjun",
            phone_number="9876543210",
            shipping_address="Kochi, Kerala",
            total_price=1200.00,
            payment_status='Pending'
        )
        OrderItem.objects.create(
            order=self.order,
            product=self.product,
            price=1200.00,
            quantity=2
        )

    def test_payment_verify_idempotency_prevents_double_stock_deduction(self):
        payload = {
            'db_order_id': self.order.id,
            'razorpay_order_id': 'demo_order_123',
            'razorpay_payment_id': 'pay_test_456',
            'razorpay_signature': 'dummy_sig'
        }

        # First verification
        res1 = self.client.post(
            reverse('payment_verify'),
            data=json.dumps(payload),
            content_type='application/json'
        )
        self.assertEqual(res1.status_code, 200)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 8)  # 10 - 2 = 8

        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, 'Completed')

        # Second verification (simulating browser duplicate POST or network retry)
        res2 = self.client.post(
            reverse('payment_verify'),
            data=json.dumps(payload),
            content_type='application/json'
        )
        self.assertEqual(res2.status_code, 200)
        self.product.refresh_from_db()
        # Stock MUST remain 8, NOT deducted a second time to 6!
        self.assertEqual(self.product.stock, 8)

class OrderHistoryProtectionTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('admin_tester', 'admin@test.com', 'password123')
        self.client = Client()
        self.client.login(username='admin_tester', password='password123')

        self.category = Category.objects.create(name="Watches")
        self.product = Product.objects.create(
            category=self.category,
            name="Classic Watch",
            price=2500.00,
            stock=5,
            is_trending=True
        )
        self.order = Order.objects.create(
            full_name="Buyer",
            phone_number="9876543210",
            shipping_address="Trivandrum",
            total_price=2500.00,
            payment_status='Completed'
        )
        self.order_item = OrderItem.objects.create(
            order=self.order,
            product=self.product,
            price=2500.00,
            quantity=1
        )

    def test_product_with_orders_cannot_be_deleted(self):
        # Attempt to delete product
        res = self.client.get(reverse('product_delete', kwargs={'pk': self.product.pk}), follow=True)
        self.assertEqual(res.status_code, 200)
        
        # Product record must still exist
        self.assertTrue(Product.objects.filter(pk=self.product.pk).exists())
        
        # Product stock should be 0 and unlisted
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 0)
        self.assertFalse(self.product.is_trending)

        # Order item receipt must still be intact
        self.assertTrue(OrderItem.objects.filter(pk=self.order_item.pk).exists())

    def test_category_with_ordered_products_cannot_be_deleted(self):
        res = self.client.get(reverse('category_delete', kwargs={'pk': self.category.pk}), follow=True)
        self.assertEqual(res.status_code, 200)

        # Category must still exist
        self.assertTrue(Category.objects.filter(pk=self.category.pk).exists())

class OpenRedirectProtectionTests(TestCase):
    def setUp(self):
        from django.test import RequestFactory
        self.factory = RequestFactory()

    def test_safe_referer_blocks_external_domains(self):
        req = self.factory.get('/', HTTP_HOST='ashasstore.in', HTTP_REFERER='https://evil-attacker.com/steal')
        safe_url = safe_referer(req, fallback='home')
        self.assertEqual(safe_url, 'home')

    def test_safe_referer_allows_internal_domain(self):
        req = self.factory.get('/', HTTP_HOST='ashasstore.in', HTTP_REFERER='https://ashasstore.in/cart/')
        safe_url = safe_referer(req, fallback='home')
        self.assertEqual(safe_url, 'https://ashasstore.in/cart/')

class CartViewTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.category = Category.objects.create(name="Shades")
        self.product = Product.objects.create(
            category=self.category,
            name="Matrix Shades",
            price=899.00,
            stock=15
        )

    def test_cart_renders_successfully_when_empty(self):
        res = self.client.get(reverse('cart'))
        self.assertEqual(res.status_code, 200)
        self.assertIn("Your shopping bag is empty", res.content.decode('utf-8'))

    def test_cart_renders_successfully_with_items_desktop_and_mobile(self):
        # Add item to cart
        self.client.get(reverse('add_to_cart', kwargs={'product_id': self.product.id}))
        
        # Test desktop rendering
        res_desktop = self.client.get(reverse('cart'))
        self.assertEqual(res_desktop.status_code, 200)
        self.assertIn("Matrix Shades", res_desktop.content.decode('utf-8'))

        # Test mobile rendering (Mobile Safari User-Agent)
        res_mobile = self.client.get(
            reverse('cart'),
            HTTP_USER_AGENT='Mozilla/5.0 (iPhone; CPU iPhone OS 16_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.5 Mobile/15E148 Safari/604.1'
        )
        self.assertEqual(res_mobile.status_code, 200)
        self.assertIn("Matrix Shades", res_mobile.content.decode('utf-8'))


class ReturnHomeButtonTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin_user = User.objects.create_superuser('admin_tester', 'admin@example.com', 'AdminPass123!')
        self.regular_user = User.objects.create_user('john_doe', 'john@example.com', 'UserPass123!')
        self.category = Category.objects.create(name="Rings")
        self.product = Product.objects.create(category=self.category, name="Silver Band", price=500, stock=5)

    def test_return_home_buttons_present_on_storefront_subpages(self):
        home_url = reverse('home')
        pages_to_test = [
            reverse('cart'),
            reverse('login'),
            reverse('register'),
        ]
        for url in pages_to_test:
            res = self.client.get(url)
            self.assertEqual(res.status_code, 200, f"Page {url} failed to load")
            content = res.content.decode('utf-8')
            # Check presence of link to home
            self.assertIn(f'href="{home_url}"', content, f"Home link missing in {url}")

        # Test checkout page when logged in and cart has item
        self.client.login(username='john_doe', password='UserPass123!')
        self.client.get(reverse('add_to_cart', kwargs={'product_id': self.product.id}))
        res_checkout = self.client.get(reverse('checkout'))
        self.assertEqual(res_checkout.status_code, 200)
        self.assertIn(f'href="{home_url}"', res_checkout.content.decode('utf-8'))

    def test_return_home_button_present_on_profile_page(self):
        self.client.login(username='john_doe', password='UserPass123!')
        res = self.client.get(reverse('profile'))
        self.assertEqual(res.status_code, 200)
        content = res.content.decode('utf-8')
        self.assertIn(f'href="{reverse("home")}"', content)

    def test_return_home_button_present_on_admin_pages(self):
        self.client.login(username='admin_tester', password='AdminPass123!')
        admin_pages = [
            reverse('adminpp_dashboard'),
            reverse('adminpp_orders'),
            reverse('category_add'),
            reverse('product_add'),
        ]
        for url in admin_pages:
            res = self.client.get(url)
            self.assertEqual(res.status_code, 200, f"Admin page {url} failed to load")
            content = res.content.decode('utf-8')
            self.assertIn(f'href="{reverse("home")}"', content, f"Home link missing in {url}")


class RazorpayWebhookTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.category = Category.objects.create(name="Chains")
        self.product = Product.objects.create(category=self.category, name="Cuban Chain", price=1000, stock=10)
        self.order = Order.objects.create(
            full_name="Webhook Tester",
            phone_number="9876543210",
            shipping_address="Calicut, Kerala",
            total_price=1000,
            razorpay_order_id="order_webhook_test_123",
            payment_status="Pending"
        )
        OrderItem.objects.create(
            order=self.order,
            product=self.product,
            price=1000,
            quantity=2
        )

    def test_webhook_marks_order_completed_and_deducts_stock(self):
        payload = {
            "event": "payment.captured",
            "payload": {
                "payment": {
                    "entity": {
                        "id": "pay_webhook_999",
                        "order_id": "order_webhook_test_123",
                        "status": "captured",
                        "amount": 100000
                    }
                }
            }
        }
        res = self.client.post(
            reverse('razorpay_webhook'),
            data=json.dumps(payload),
            content_type='application/json'
        )
        self.assertEqual(res.status_code, 200)

        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, 'Completed')
        self.assertEqual(self.order.razorpay_payment_id, 'pay_webhook_999')

        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 8)  # 10 - 2

    @patch('store.views.get_razorpay_client')
    def test_webhook_payment_authorized_auto_captures_and_completes_order(self, mock_client_getter):
        mock_client = MagicMock()
        mock_client.payment.capture.return_value = {'id': 'pay_auth_123', 'status': 'captured'}
        mock_client_getter.return_value = mock_client

        payload = {
            "event": "payment.authorized",
            "payload": {
                "payment": {
                    "entity": {
                        "id": "pay_auth_123",
                        "order_id": "order_webhook_test_123",
                        "status": "authorized",
                        "amount": 100000
                    }
                }
            }
        }
        res = self.client.post(
            reverse('razorpay_webhook'),
            data=json.dumps(payload),
            content_type='application/json'
        )
        self.assertEqual(res.status_code, 200)
        mock_client.payment.capture.assert_called_once_with('pay_auth_123', 100000)

        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, 'Completed')
        self.assertEqual(self.order.razorpay_payment_id, 'pay_auth_123')

    @patch('store.views.get_razorpay_client')
    def test_webhook_payment_authorized_auto_refunds_if_capture_fails(self, mock_client_getter):
        mock_client = MagicMock()
        mock_client.payment.capture.side_effect = Exception("Payment capture declined by bank")
        mock_client.payment.refund.return_value = {'id': 'rfnd_auto_999', 'amount': 100000}
        mock_client_getter.return_value = mock_client

        payload = {
            "event": "payment.authorized",
            "payload": {
                "payment": {
                    "entity": {
                        "id": "pay_auth_fail_123",
                        "order_id": "order_webhook_test_123",
                        "status": "authorized",
                        "amount": 100000
                    }
                }
            }
        }
        res = self.client.post(
            reverse('razorpay_webhook'),
            data=json.dumps(payload),
            content_type='application/json'
        )
        self.assertEqual(res.status_code, 200)
        mock_client.payment.capture.assert_called_once_with('pay_auth_fail_123', 100000)
        mock_client.payment.refund.assert_called_once()

        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, 'Refunded')
        self.assertEqual(self.order.razorpay_refund_id, 'rfnd_auto_999')
        self.assertEqual(float(self.order.refund_amount), 1000.0)

    def test_webhook_refund_processed_marks_order_refunded_and_restocks(self):
        # Set order as completed first with reduced stock
        self.order.payment_status = 'Completed'
        self.order.razorpay_payment_id = 'pay_to_refund_123'
        self.order.save()
        self.product.stock = 8
        self.product.save()

        payload = {
            "event": "refund.processed",
            "payload": {
                "refund": {
                    "entity": {
                        "id": "rfnd_full_123",
                        "payment_id": "pay_to_refund_123",
                        "amount": 100000,
                        "status": "processed"
                    }
                }
            }
        }
        res = self.client.post(
            reverse('razorpay_webhook'),
            data=json.dumps(payload),
            content_type='application/json'
        )
        self.assertEqual(res.status_code, 200)

        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, 'Refunded')
        self.assertEqual(self.order.razorpay_refund_id, 'rfnd_full_123')
        self.assertEqual(float(self.order.refund_amount), 1000.0)

        # Inventory restored (8 + 2 = 10)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 10)

    def test_webhook_get_method_rejected(self):
        res = self.client.get(reverse('razorpay_webhook'))
        self.assertEqual(res.status_code, 405)


class ShippingCalculationTests(TestCase):
    def setUp(self):
        self.cat_shades = Category.objects.create(name="Shades", slug="shades")
        self.cat_rings = Category.objects.create(name="Rings", slug="rings")
        self.cat_bracelets = Category.objects.create(name="Bracelets", slug="bracelets")
        self.shade_product = Product.objects.create(
            category=self.cat_shades,
            name="Y2K Retro Shades",
            price=999.00,
            stock=10
        )
        self.ring_product = Product.objects.create(
            category=self.cat_rings,
            name="Obsidian Ring",
            price=499.00,
            stock=10
        )
        self.bracelet_product = Product.objects.create(
            category=self.cat_bracelets,
            name="Matte Black Beaded Bracelet",
            price=899.00,
            discount_price=699.00,
            stock=10
        )

    def test_check_cart_has_shades(self):
        self.assertTrue(check_cart_has_shades([self.shade_product]))
        self.assertFalse(check_cart_has_shades([self.ring_product]))
        self.assertTrue(check_cart_has_shades([self.ring_product, self.shade_product]))

    def test_calculate_shipping_outside_kerala(self):
        # Outside Kerala is flat 95 regardless of products
        fee_ring = calculate_shipping_fee([self.ring_product], delivery_region="outside_kerala")
        fee_shade = calculate_shipping_fee([self.shade_product], delivery_region="outside_kerala")
        self.assertEqual(fee_ring, 95.0)
        self.assertEqual(fee_shade, 95.0)

    def test_calculate_shipping_inside_kerala_shades(self):
        # Inside Kerala with shades is 65
        fee = calculate_shipping_fee([self.shade_product], delivery_region="kerala")
        self.assertEqual(fee, 65.0)
        # Inside Kerala with both shade and ring is 65
        fee_mixed = calculate_shipping_fee([self.ring_product, self.shade_product], delivery_region="kerala")
        self.assertEqual(fee_mixed, 65.0)

    def test_calculate_shipping_inside_kerala_other_products(self):
        # Inside Kerala for other products (no shades) is 55
        fee = calculate_shipping_fee([self.ring_product], delivery_region="kerala")
        self.assertEqual(fee, 55.0)

    def test_calculate_shipping_featured_bracelet_standard_rate(self):
        # Featured bracelet now uses standard shipping rates: ₹55 inside Kerala, ₹95 outside Kerala
        fee_kerala = calculate_shipping_fee([self.bracelet_product], delivery_region="kerala")
        fee_outside = calculate_shipping_fee([self.bracelet_product], delivery_region="outside_kerala")
        self.assertEqual(fee_kerala, 55.0)
        self.assertEqual(fee_outside, 95.0)

    def test_is_kerala_pincode(self):
        # Kerala postal circle PIN codes (67xxxx, 68xxxx, 69xxxx)
        self.assertTrue(is_kerala_pincode("673001"))  # Kozhikode
        self.assertTrue(is_kerala_pincode("682001"))  # Kochi
        self.assertTrue(is_kerala_pincode("695001"))  # Thiruvananthapuram
        self.assertTrue(is_kerala_pincode("670001"))  # Kannur
        self.assertTrue(is_kerala_pincode("673 001")) # Spaces handled
        self.assertTrue(is_kerala_pincode(682001))    # Integer handled

        # Outside Kerala
        self.assertFalse(is_kerala_pincode("560001")) # Bengaluru, Karnataka
        self.assertFalse(is_kerala_pincode("110001")) # New Delhi
        self.assertFalse(is_kerala_pincode("400001")) # Mumbai, Maharashtra
        self.assertFalse(is_kerala_pincode("600001")) # Chennai, Tamil Nadu
        self.assertFalse(is_kerala_pincode("700001")) # Kolkata, West Bengal
        self.assertFalse(is_kerala_pincode("123"))    # Too short
        self.assertFalse(is_kerala_pincode(""))       # Empty

    def test_calculate_shipping_with_pincode(self):
        # Kerala PIN (673001) -> ₹55 for rings, ₹65 for shades
        self.assertEqual(calculate_shipping_fee([self.ring_product], pincode="673001"), 55.0)
        self.assertEqual(calculate_shipping_fee([self.shade_product], pincode="682001"), 65.0)
        self.assertEqual(calculate_shipping_fee([self.ring_product, self.shade_product], pincode="695001"), 65.0)

        # Outside Kerala PIN (560001, 110001) -> ₹95 flat
        self.assertEqual(calculate_shipping_fee([self.ring_product], pincode="560001"), 95.0)
        self.assertEqual(calculate_shipping_fee([self.shade_product], pincode="110001"), 95.0)

        # Featured bracelet uses standard shipping rates (55 Kerala, 95 Outside)
        self.assertEqual(calculate_shipping_fee([self.bracelet_product], pincode="673001"), 55.0)
        self.assertEqual(calculate_shipping_fee([self.bracelet_product], pincode="560001"), 95.0)


@override_settings(ACTIVE_PAYMENT_GATEWAY='razorpay')
class CheckoutShippingIntegrationTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username="testbuyer", password="testpassword123")
        self.client.login(username="testbuyer", password="testpassword123")
        
        self.cat_shades = Category.objects.create(name="Shades", slug="shades")
        self.cat_rings = Category.objects.create(name="Rings", slug="rings")
        
        self.shade_product = Product.objects.create(
            category=self.cat_shades,
            name="McStan Shades",
            price=800.00,
            stock=5
        )
        self.ring_product = Product.objects.create(
            category=self.cat_rings,
            name="Dragon Ring",
            price=300.00,
            stock=5
        )

    @patch('store.views.get_razorpay_client')
    def test_checkout_post_inside_kerala_other_products(self, mock_get_client):
        mock_client = MagicMock()
        mock_client.order.create.return_value = {'id': 'order_rzp_mock_55', 'amount': 35500}
        mock_get_client.return_value = mock_client

        # Put ring in cart (subtotal = 300)
        CartItem.objects.create(user=self.user, product=self.ring_product, quantity=1)

        res = self.client.post(reverse('checkout'), {
            'full_name': 'Buyer One',
            'phone_number': '9876543210',
            'shipping_address': 'Kozhikode, Kerala',
            'delivery_region': 'kerala',
            'payment_method': 'upi'
        })
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data['status'], 'success')
        self.assertEqual(data['subtotal'], 300.0)
        self.assertEqual(data['shipping_fee'], 55.0)
        self.assertEqual(data['total'], 355.0)
        self.assertEqual(data['amount'], 35500)

        order = Order.objects.get(id=data['db_order_id'])
        self.assertEqual(float(order.shipping_fee), 55.0)
        self.assertEqual(float(order.total_price), 355.0)

    @patch('store.views.get_razorpay_client')
    def test_checkout_post_inside_kerala_with_shades(self, mock_get_client):
        mock_client = MagicMock()
        mock_client.order.create.return_value = {'id': 'order_rzp_mock_65', 'amount': 86500}
        mock_get_client.return_value = mock_client

        # Put shade in cart (subtotal = 800)
        CartItem.objects.create(user=self.user, product=self.shade_product, quantity=1)

        res = self.client.post(reverse('checkout'), {
            'full_name': 'Buyer Two',
            'phone_number': '9876543210',
            'shipping_address': 'Ernakulam, Kerala',
            'delivery_region': 'kerala',
            'payment_method': 'upi'
        })
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data['shipping_fee'], 65.0)
        self.assertEqual(data['total'], 865.0)
        self.assertEqual(data['amount'], 86500)

        order = Order.objects.get(id=data['db_order_id'])
        self.assertEqual(float(order.shipping_fee), 65.0)
        self.assertEqual(float(order.total_price), 865.0)

    @patch('store.views.get_razorpay_client')
    def test_checkout_post_outside_kerala(self, mock_get_client):
        mock_client = MagicMock()
        mock_client.order.create.return_value = {'id': 'order_rzp_mock_95', 'amount': 39500}
        mock_get_client.return_value = mock_client

        # Put ring in cart (subtotal = 300)
        CartItem.objects.create(user=self.user, product=self.ring_product, quantity=1)

        res = self.client.post(reverse('checkout'), {
            'full_name': 'Buyer Three',
            'phone_number': '9876543210',
            'shipping_address': 'Bangalore, Karnataka',
            'delivery_region': 'outside_kerala',
            'payment_method': 'upi'
        })
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data['shipping_fee'], 95.0)
        self.assertEqual(data['total'], 395.0)
        self.assertEqual(data['amount'], 39500)

        order = Order.objects.get(id=data['db_order_id'])
        self.assertEqual(float(order.shipping_fee), 95.0)
        self.assertEqual(float(order.total_price), 395.0)

    @patch('store.views.get_razorpay_client')
    def test_checkout_post_featured_bracelet_standard_shipping(self, mock_get_client):
        mock_client = MagicMock()
        mock_client.order.create.return_value = {'id': 'order_rzp_mock_1', 'amount': 75400}
        mock_get_client.return_value = mock_client

        cat_bracelets = Category.objects.create(name="Bracelets", slug="bracelets")
        bracelet = Product.objects.create(
            category=cat_bracelets,
            name="Matte Black Beaded Bracelet",
            price=899.00,
            discount_price=699.00,
            stock=5
        )

        CartItem.objects.create(user=self.user, product=bracelet, quantity=1)

        res = self.client.post(reverse('checkout'), {
            'full_name': 'Tester',
            'phone_number': '9876543210',
            'shipping_address': 'Calicut, Kerala',
            'delivery_region': 'kerala',
            'payment_method': 'upi'
        })
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data['status'], 'success')
        self.assertEqual(data['subtotal'], 699.0)
        self.assertEqual(data['shipping_fee'], 55.0)
        self.assertEqual(data['total'], 754.0)
        self.assertEqual(data['amount'], 75400)

        order = Order.objects.get(id=data['db_order_id'])
        self.assertEqual(float(order.shipping_fee), 55.0)
        self.assertEqual(float(order.total_price), 754.0)

    @patch('store.views.get_razorpay_client')
    def test_checkout_post_with_kerala_pincode_auto_calculates_kerala_shipping(self, mock_get_client):
        mock_client = MagicMock()
        mock_client.order.create.return_value = {'id': 'order_rzp_mock_kerala_pin', 'amount': 35500}
        mock_get_client.return_value = mock_client

        CartItem.objects.create(user=self.user, product=self.ring_product, quantity=1)

        res = self.client.post(reverse('checkout'), {
            'full_name': 'Kerala Buyer',
            'phone_number': '9876543210',
            'pincode': '673001',
            'city': 'Kozhikode',
            'shipping_address': 'Flat 4A, Marine Heights',
            'payment_method': 'upi'
        })
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data['status'], 'success')
        self.assertEqual(data['shipping_fee'], 55.0)
        self.assertEqual(data['delivery_region'], 'kerala')
        self.assertEqual(data['pincode'], '673001')
        self.assertEqual(data['total'], 355.0)

        order = Order.objects.get(id=data['db_order_id'])
        self.assertEqual(order.pincode, '673001')
        self.assertEqual(order.city, 'Kozhikode')
        self.assertEqual(order.delivery_region, 'kerala')
        self.assertEqual(float(order.shipping_fee), 55.0)

        # Profile is updated automatically
        profile = Profile.objects.get(user=self.user)
        self.assertEqual(profile.pincode, '673001')
        self.assertEqual(profile.city, 'Kozhikode')

    @patch('store.views.get_razorpay_client')
    def test_checkout_post_with_outside_kerala_pincode_auto_calculates_outside_shipping(self, mock_get_client):
        mock_client = MagicMock()
        mock_client.order.create.return_value = {'id': 'order_rzp_mock_outside_pin', 'amount': 39500}
        mock_get_client.return_value = mock_client

        CartItem.objects.create(user=self.user, product=self.ring_product, quantity=1)

        res = self.client.post(reverse('checkout'), {
            'full_name': 'Bangalore Buyer',
            'phone_number': '9876543210',
            'pincode': '560001',
            'city': 'Bengaluru',
            'shipping_address': 'MG Road, Residency Building',
            'payment_method': 'upi'
        })
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data['status'], 'success')
        self.assertEqual(data['shipping_fee'], 95.0)
        self.assertEqual(data['delivery_region'], 'outside_kerala')
        self.assertEqual(data['pincode'], '560001')
        self.assertEqual(data['total'], 395.0)

        order = Order.objects.get(id=data['db_order_id'])
        self.assertEqual(order.pincode, '560001')
        self.assertEqual(order.city, 'Bengaluru')
        self.assertEqual(order.delivery_region, 'outside_kerala')
        self.assertEqual(float(order.shipping_fee), 95.0)

    @patch('store.views.get_razorpay_client')
    def test_outside_kerala_pincode_forces_mandatory_95_even_if_user_requests_kerala_rate(self, mock_get_client):
        """User outside Kerala has no option to select Kerala rate; backend strictly enforces mandatory ₹95 fee."""
        mock_client = MagicMock()
        mock_client.order.create.return_value = {'id': 'order_rzp_mock_tamper_attempt', 'amount': 39500}
        mock_get_client.return_value = mock_client

        CartItem.objects.create(user=self.user, product=self.ring_product, quantity=1)

        # Attempt to submit an outside-Kerala PIN with 'delivery_region': 'kerala'
        res = self.client.post(reverse('checkout'), {
            'full_name': 'Sneaky Buyer',
            'phone_number': '9876543210',
            'pincode': '560001', # Bengaluru PIN
            'city': 'Bengaluru',
            'shipping_address': 'Brigade Road, Bengaluru',
            'delivery_region': 'kerala', # Trying to cheat inside Kerala rate
            'payment_method': 'upi'
        })
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data['status'], 'success')
        # Mandatory ₹95 applied regardless of requested 'kerala' region!
        self.assertEqual(data['shipping_fee'], 95.0)
        self.assertEqual(data['delivery_region'], 'outside_kerala')
        self.assertEqual(data['total'], 395.0)

        order = Order.objects.get(id=data['db_order_id'])
        self.assertEqual(order.delivery_region, 'outside_kerala')
        self.assertEqual(float(order.shipping_fee), 95.0)

    def test_profile_update_form_pincode_validation(self):
        profile = Profile.objects.get(user=self.user)
        
        # Valid 6-digit Kerala PIN
        form_valid = ProfileUpdateForm({
            'phone_number': '9876543210',
            'pincode': '673001',
            'city': 'Kozhikode',
            'address': 'Beach Road'
        }, instance=profile)
        self.assertTrue(form_valid.is_valid())
        saved = form_valid.save()
        self.assertEqual(saved.pincode, '673001')

        # Invalid PIN (not 6 digits)
        form_invalid = ProfileUpdateForm({
            'phone_number': '9876543210',
            'pincode': '123',
            'city': 'Kozhikode',
            'address': 'Beach Road'
        }, instance=profile)
        self.assertFalse(form_invalid.is_valid())
        self.assertIn('pincode', form_invalid.errors)


class SessionSecurityTests(TestCase):
    def setUp(self):
        self.password = "SecTestPass123!"
        self.customer_user = User.objects.create_user(
            username="customer_user",
            email="customer@example.com",
            password=self.password
        )
        self.staff_user = User.objects.create_user(
            username="staff_user",
            email="staff@example.com",
            password=self.password,
            is_staff=True
        )

    def test_settings_session_expire_at_browser_close(self):
        """Settings must enforce session termination upon browser closure."""
        from django.conf import settings
        self.assertTrue(settings.SESSION_EXPIRE_AT_BROWSER_CLOSE)
        self.assertEqual(settings.SESSION_IDLE_TIMEOUT_STAFF, 1800)
        self.assertEqual(settings.SESSION_IDLE_TIMEOUT_CUSTOMER, 7200)

    def test_login_page_renders_clean_platform(self):
        """Login page must render the unified luxury platform for both members and staff."""
        response = self.client.get(reverse('login'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "SIGN IN")
        self.assertContains(response, "Protected by Session Security")

    def test_login_page_renders_expired_notice(self):
        """Visiting login with ?expired=1 must render the session expired alert."""
        response = self.client.get(f"{reverse('login')}?expired=1")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Session Expired")
        self.assertContains(response, "Your previous session was closed due to inactivity or closing your browser.")

    def test_login_page_renders_admin_target_notice(self):
        """Visiting login with next targeting admin portal must render administrative verification notice."""
        response = self.client.get(f"{reverse('login')}?next=/adminpp/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Administrative Verification")
        self.assertContains(response, "Staff credentials with administrative privileges are required")

    def test_staff_login_enforces_browser_close_expiry(self):
        """When staff logs in, session must strictly expire on browser close."""
        response = self.client.post(reverse('login'), {
            'username': 'staff_user',
            'password': self.password,
        })
        self.assertEqual(response.status_code, 302)
        session = self.client.session
        self.assertTrue(session.get_expire_at_browser_close())
        self.assertIn('_last_activity', session)

    def test_customer_login_remember_me_options(self):
        """Customer without remember_me expires on browser close; with remember_me lasts longer."""
        # Without remember_me
        self.client.post(reverse('login'), {
            'username': 'customer_user',
            'password': self.password,
        })
        self.assertTrue(self.client.session.get_expire_at_browser_close())
        self.client.logout()

        # With remember_me
        self.client.post(reverse('login'), {
            'username': 'customer_user',
            'password': self.password,
            'remember_me': 'on',
        })
        self.assertFalse(self.client.session.get_expire_at_browser_close())

    def test_middleware_idle_timeout_auto_logouts_staff(self):
        """Staff inactive for more than 30 minutes (1800s) must be logged out and redirected."""
        self.client.post(reverse('login'), {
            'username': 'staff_user',
            'password': self.password,
        })
        # Fast-forward last_activity by 1900 seconds in the past
        s = self.client.session
        s['_last_activity'] = timezone.now().timestamp() - 1900
        s.save()

        # Next request must detect timeout, log user out, and redirect to login?expired=1
        response = self.client.get(reverse('profile'))
        self.assertEqual(response.status_code, 302)
        self.assertIn('/login/?expired=1', response.url)

        # Confirm session is flushed and user is no longer logged in
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_middleware_idle_timeout_ajax_response(self):
        """AJAX request on expired session must return 401 with JSON session_expired."""
        self.client.post(reverse('login'), {
            'username': 'staff_user',
            'password': self.password,
        })
        s = self.client.session
        s['_last_activity'] = timezone.now().timestamp() - 1900
        s.save()

        response = self.client.get(reverse('profile'), HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(response.status_code, 401)
        data = response.json()
        self.assertEqual(data.get('status'), 'session_expired')

    def test_logout_flushes_session(self):
        """Logging out must completely flush session and redirect safely."""
        self.client.post(reverse('login'), {
            'username': 'customer_user',
            'password': self.password,
        })
        self.assertIn('_auth_user_id', self.client.session)

        response = self.client.get(reverse('logout'))
        self.assertEqual(response.status_code, 302)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_non_staff_logging_into_admin_target_redirects_safely(self):
        """Non-staff member logging in targeting admin portal must be safely redirected with notice."""
        response = self.client.post(f"{reverse('login')}?next=/adminpp/", {
            'username': 'customer_user',
            'password': self.password,
            'next': '/adminpp/',
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Staff privileges are required to access the Admin Portal")


class CategoryPagesAndCardDesignTests(TestCase):
    def setUp(self):
        self.cat_rings = Category.objects.create(name="Rings", slug="rings")
        self.cat_shades = Category.objects.create(name="Shades", slug="shades")
        self.ring_prod = Product.objects.create(
            category=self.cat_rings,
            name="Vampire Bat Ring",
            price=399.00,
            discount_price=299.00,
            stock=5,
            is_trending=True
        )
        self.shade_prod = Product.objects.create(
            category=self.cat_shades,
            name="Futuristic Y2K Shades",
            price=499.00,
            stock=3,
            is_trending=False
        )

    def test_category_detail_view_renders_products(self):
        """Dedicated category page renders products with 5-col minimalist cards and RS. pricing without description."""
        response = self.client.get(reverse('category_detail', kwargs={'slug': 'rings'}))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'category_detail.html')
        self.assertContains(response, "RINGS")
        self.assertContains(response, "VAMPIRE BAT RING")
        self.assertContains(response, "RS. 299.00")
        self.assertContains(response, "luxury-product-grid")
        self.assertNotContains(response, "Curated statement rings designed with")

    def test_category_detail_404_for_invalid_slug(self):
        """Invalid category slug must return 404."""
        response = self.client.get(reverse('category_detail', kwargs={'slug': 'unknown-cat'}))
        self.assertEqual(response.status_code, 404)

    def test_home_view_shows_trending_and_routes_categories_to_pages(self):
        """Homepage must show New Drop items and link collections to dedicated pages without rendering full stacked category lists."""
        response = self.client.get(reverse('home'))
        self.assertEqual(response.status_code, 200)
        # New Drop section must be present
        self.assertContains(response, "NEW DROP")
        self.assertNotContains(response, "TRENDING NOW")
        self.assertContains(response, "VAMPIRE BAT RING")
        self.assertContains(response, "RS. 299.00")
        # Category links must route to dedicated pages
        self.assertContains(response, reverse('category_detail', kwargs={'slug': 'rings'}))
        self.assertContains(response, reverse('category_detail', kwargs={'slug': 'shades'}))
        # Stacked category product sections must NOT exist on home
        self.assertNotContains(response, 'id="section-shades"')
        self.assertNotContains(response, 'id="section-rings"')

    def test_product_detail_view_renders_large_image_and_share_button(self):
        """Product page renders large image without INR badge or flag, uppercase title, RS. price, share button, Add to Cart, Buy It Now, and WhatsApp enquiry."""
        response = self.client.get(reverse('product_detail', kwargs={'pk': self.ring_prod.id}))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'product_detail.html')
        self.assertContains(response, "VAMPIRE BAT RING")
        self.assertContains(response, "RS. 299.00")
        self.assertNotContains(response, "🇮🇳")
        self.assertNotContains(response, "pdp-currency-badge")
        self.assertContains(response, "pdp-share-icon-btn")
        self.assertContains(response, "ADD TO CART")
        self.assertContains(response, "BUY IT NOW")
        self.assertContains(response, "ENQUIRE ON WHATSAPP")
        self.assertContains(response, "collapseDescription")
        self.assertContains(response, "DESCRIPTION")
        self.assertContains(response, "SHIPPING &amp; DELIVERY")

    def test_product_detail_slug_routing(self):
        """Product page is accessible via slug or numeric id slug."""
        response = self.client.get(reverse('product_detail_slug', kwargs={'slug': 'vampire-bat-ring'}))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "VAMPIRE BAT RING")

    def test_buy_now_adds_item_and_redirects_to_checkout(self):
        """Buy It Now view adds product to user's cart and immediately redirects to checkout."""
        response = self.client.get(reverse('buy_now', kwargs={'product_id': self.ring_prod.id}))
        self.assertRedirects(response, reverse('checkout'), fetch_redirect_response=False)
        session = self.client.session
        cart = session.get('cart', {})
        self.assertEqual(cart.get(str(self.ring_prod.id)), 1)

    def test_sitemap_xml_includes_product_urls(self):
        """Dynamic sitemap must include product URLs for Google indexing."""
        response = self.client.get(reverse('sitemap_xml'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"/product/{self.ring_prod.id}/")
        self.assertContains(response, f"/product/{self.shade_prod.id}/")

    def test_ajax_add_to_cart_returns_json_and_updates_count(self):
        """AJAX request to add_to_cart must return 200 JSON with cart_item_count."""
        response = self.client.get(
            reverse('add_to_cart', kwargs={'product_id': self.ring_prod.id}),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['status'], 'success')
        self.assertEqual(data['cart_item_count'], 1)
        self.assertEqual(data['product_id'], self.ring_prod.id)

    def test_product_detail_open_graph_tags(self):
        """Product detail page must render product-specific Open Graph and Twitter Card tags."""
        response = self.client.get(reverse('product_detail', kwargs={'pk': self.ring_prod.id}))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'property="og:title" content="{self.ring_prod.name} | RS. 299 | ASHAS STORE Kozhikode"')
        self.assertContains(response, f'name="twitter:title" content="{self.ring_prod.name} | RS. 299 | ASHAS STORE"')

    def test_cart_page_links_items_to_product_detail(self):
        """Cart page must link product thumbnail and name to product detail page."""
        # Add product to cart
        self.client.get(reverse('add_to_cart', kwargs={'product_id': self.ring_prod.id}))
        response = self.client.get(reverse('cart'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse('product_detail', kwargs={'pk': self.ring_prod.id}))

    def test_dynamic_category_page_generation_when_category_added_manually(self):
        """When a category is created manually, its dedicated page, shortcuts (.html, direct slug), and navigation work automatically."""
        new_cat = Category.objects.create(name="Luxury Pendants")
        self.assertEqual(new_cat.slug, "luxury-pendants")

        # 1. /category/<slug>/
        resp = self.client.get(f'/category/{new_cat.slug}/')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "LUXURY PENDANTS")
        self.assertContains(resp, "NEW ARRIVALS DROPPING SOON")

        # 2. /<slug>/
        resp = self.client.get(f'/{new_cat.slug}/')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "LUXURY PENDANTS")

        # 3. /<slug>.html
        resp = self.client.get(f'/{new_cat.slug}.html')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "LUXURY PENDANTS")

        # 4. Appears automatically on home collections
        home_resp = self.client.get(reverse('home'))
        self.assertContains(home_resp, "Luxury Pendants")
        self.assertContains(home_resp, f"/category/{new_cat.slug}/")


class ProductFourPhotoAndLookbookTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.category, _ = Category.objects.get_or_create(name="Rings", defaults={'slug': 'rings'})
        self.product_multi = Product.objects.create(
            category=self.category,
            name="Four Photo Signet Ring",
            price=1299.00,
            image_url="https://example.com/photo1.webp",
            image_2_url="https://example.com/photo2.webp",
            image_3_url="https://example.com/photo3.webp",
            image_4_url="https://example.com/photo4.webp",
            stock=5
        )
        self.product_single = Product.objects.create(
            category=self.category,
            name="Single Photo Ring",
            price=899.00,
            image_url="https://example.com/single.webp",
            stock=3
        )

    def test_product_display_image_is_always_first_photo(self):
        """Primary display_image must always return the first photo (image / image_url)."""
        self.assertEqual(self.product_multi.display_image, "https://example.com/photo1.webp")
        self.assertEqual(self.product_single.display_image, "https://example.com/single.webp")

    def test_gallery_images_property_ordering_and_count(self):
        """gallery_images must return all valid photos with Photo 1 guaranteed at index 0."""
        self.assertEqual(self.product_multi.photo_count, 4)
        gallery = self.product_multi.gallery_images
        self.assertEqual(len(gallery), 4)
        self.assertEqual(gallery[0], "https://example.com/photo1.webp")
        self.assertEqual(gallery[1], "https://example.com/photo2.webp")
        self.assertEqual(gallery[2], "https://example.com/photo3.webp")
        self.assertEqual(gallery[3], "https://example.com/photo4.webp")

        self.assertEqual(self.product_single.photo_count, 1)
        self.assertEqual(self.product_single.gallery_images, ["https://example.com/single.webp"])

    def test_product_form_supports_four_photos(self):
        """ProductForm must accept all 4 photo URL and file fields."""
        form = ProductForm(data={
            'category': self.category.id,
            'name': 'Form Tested Ring',
            'price': 999,
            'image_url': 'https://example.com/f1.webp',
            'image_2_url': 'https://example.com/f2.webp',
            'image_3_url': 'https://example.com/f3.webp',
            'image_4_url': 'https://example.com/f4.webp',
            'stock': 10
        })
        self.assertTrue(form.is_valid(), form.errors)
        saved = form.save()
        self.assertEqual(saved.photo_count, 4)
        self.assertEqual(saved.display_image, 'https://example.com/f1.webp')

    def test_product_detail_page_renders_four_photo_carousel(self):
        """PDP must render the interactive thumbnail carousel with all 4 photos below main image and no INR badge."""
        resp = self.client.get(reverse('product_detail', kwargs={'pk': self.product_multi.id}))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'id="pdpCarouselWrapper"')
        self.assertContains(resp, 'class="pdp-thumbnails-strip"')
        self.assertContains(resp, 'https://example.com/photo1.webp')
        self.assertContains(resp, 'https://example.com/photo2.webp')
        self.assertContains(resp, 'https://example.com/photo3.webp')
        self.assertContains(resp, 'https://example.com/photo4.webp')
        self.assertNotContains(resp, 'pdp-currency-badge')
        self.assertNotContains(resp, '>INR<')

    def test_chain_and_shade_products_render_carousel_design(self):
        """Chain and Shade products with 4 photos must render the full carousel dock and navigation."""
        cat_chains = Category.objects.create(name="Chains Test", slug="chains-test")
        chain_product = Product.objects.create(
            category=cat_chains,
            name="Cuban Chain Test",
            price=1299.00,
            image_url="https://example.com/chain1.webp",
            image_2_url="https://example.com/chain2.webp",
            image_3_url="https://example.com/chain3.webp",
            image_4_url="https://example.com/chain4.webp",
            stock=5
        )
        cat_shades = Category.objects.create(name="Shades Test", slug="shades-test")
        shade_product = Product.objects.create(
            category=cat_shades,
            name="Y2K Shades Test",
            price=799.00,
            image_url="https://example.com/shade1.webp",
            image_2_url="https://example.com/shade2.webp",
            image_3_url="https://example.com/shade3.webp",
            image_4_url="https://example.com/shade4.webp",
            stock=4
        )
        # Verify chain product PDP renders carousel
        chain_resp = self.client.get(reverse('product_detail', kwargs={'pk': chain_product.id}))
        self.assertEqual(chain_resp.status_code, 200)
        self.assertContains(chain_resp, 'id="pdpCarouselWrapper"')
        self.assertContains(chain_resp, 'class="pdp-thumbnails-strip"')
        self.assertContains(chain_resp, 'https://example.com/chain1.webp')
        self.assertContains(chain_resp, 'https://example.com/chain2.webp')
        self.assertContains(chain_resp, 'https://example.com/chain3.webp')
        self.assertContains(chain_resp, 'https://example.com/chain4.webp')

        # Verify shade product PDP renders carousel
        shade_resp = self.client.get(reverse('product_detail', kwargs={'pk': shade_product.id}))
        self.assertEqual(shade_resp.status_code, 200)
        self.assertContains(shade_resp, 'id="pdpCarouselWrapper"')
        self.assertContains(shade_resp, 'class="pdp-thumbnails-strip"')
        self.assertContains(shade_resp, 'https://example.com/shade1.webp')
        self.assertContains(shade_resp, 'https://example.com/shade2.webp')
        self.assertContains(shade_resp, 'https://example.com/shade3.webp')
        self.assertContains(shade_resp, 'https://example.com/shade4.webp')

    def test_product_form_renders_batch_multi_upload_option_and_all_four_slots(self):
        """Staff product form must render the batch upload option and all 4 photo slot inputs."""
        staff_user = User.objects.create_user(username="staffadmin_photos", password="password123", is_staff=True)
        self.client.login(username="staffadmin_photos", password="password123")
        resp = self.client.get(reverse('product_add'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'id="batch_images_input"')
        self.assertContains(resp, 'id="batchDropZone"')
        self.assertContains(resp, 'id="previewSlot1"')
        self.assertContains(resp, 'id="previewSlot2"')
        self.assertContains(resp, 'id="previewSlot3"')
        self.assertContains(resp, 'id="previewSlot4"')
        self.assertContains(resp, 'id="galleryLiveStrip"')

    @patch('cloudinary.uploader.upload')
    def test_product_create_handles_batch_images_upload(self, mock_upload):
        """Staff product add view must map uploaded batch_images to product image slots."""
        mock_upload.return_value = {
            'public_id': 'ashas/products/test_upload',
            'secure_url': 'https://res.cloudinary.com/dummy/uploaded.png'
        }
        from django.core.files.uploadedfile import SimpleUploadedFile
        staff_user = User.objects.create_user(username="staffadmin_batch", password="password123", is_staff=True)
        self.client.login(username="staffadmin_batch", password="password123")
        png_data = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
        f1 = SimpleUploadedFile("b1.png", png_data, content_type="image/png")
        f2 = SimpleUploadedFile("b2.png", png_data, content_type="image/png")
        
        post_data = {
            'category': self.category.id,
            'name': 'Batch Uploaded Product',
            'price': 899,
            'stock': 10,
            'batch_images': [f1, f2],
        }
        resp = self.client.post(reverse('product_add'), post_data)
        self.assertEqual(resp.status_code, 302)
        created_p = Product.objects.get(name='Batch Uploaded Product')
        self.assertTrue(bool(created_p.image))
        self.assertTrue(bool(created_p.image_2))

    def test_index_page_renders_oldtheory_style_spotlights_and_collections(self):
        """Index page must render Old Theory editorial sections below trending section with 7 unique photos."""
        resp = self.client.get(reverse('home'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'id="section-lookbook"')
        self.assertContains(resp, 'Oakley Splice Sunglasses (2002–2005)')
        self.assertContains(resp, 'Designed by Peter Yee')
        self.assertContains(resp, 'Timeless classics')
        self.assertContains(resp, 'Latest addition')
        self.assertContains(resp, 'Shop Favorite Collections')
        self.assertContains(resp, 'The New Arrivals')
        self.assertContains(resp, 'The Signature Line')
        self.assertContains(resp, 'The Limited Edition')
        self.assertContains(resp, 'The Collectives')
        self.assertNotContains(resp, 'Frequently Asked')
        self.assertNotContains(resp, "I've tried several alternatives")
        self.assertContains(resp, 'look_1.jpg')
        self.assertContains(resp, 'look_2.jpg')
        self.assertContains(resp, 'look_3.jpg')
        self.assertContains(resp, 'look_4.jpg')
        self.assertContains(resp, 'look_5.jpg')
        self.assertContains(resp, 'look_6.jpg')
        self.assertContains(resp, 'look_7.jpg')
        self.assertContains(resp, 'EXPRESS PAN-INDIA SPEED POST DELIVERY')
        self.assertNotContains(resp, 'FREE SHIPPING')
        self.assertContains(resp, 'data-cat="rings"')
        self.assertContains(resp, 'data-cat="chains"')
        self.assertContains(resp, 'data-cat="shades"')


class ProductDescriptionAndCheckoutAddressTests(TestCase):
    def setUp(self):
        self.category = Category.objects.create(name="Chains", slug="chains")
        self.product = Product.objects.create(
            category=self.category,
            name="Cuban Link Chain",
            price=1299.00,
            discount_price=999.00,
            stock=10,
            description="Premium solid stainless steel Cuban link chain with high-polish mirror finish."
        )
        self.staff_user = User.objects.create_user(
            username='admin_test',
            email='admin@ashasstore.in',
            password='Password123!',
            is_staff=True
        )
        self.customer = User.objects.create_user(
            username='customer_test',
            email='cust@ashasstore.in',
            password='Password123!'
        )

    def test_pdp_displays_product_description(self):
        """Product Detail Page renders description in the dedicated description accordion."""
        response = self.client.get(reverse('product_detail', kwargs={'pk': self.product.id}))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "DESCRIPTION")
        self.assertContains(response, "collapseDescription")
        self.assertContains(response, "Premium solid stainless steel Cuban link chain")

    def test_admin_can_edit_product_description(self):
        """Admin can manually add or update product description via product_edit."""
        self.client.login(username='admin_test', password='Password123!')
        new_desc = "Updated description with material specs: 316L Surgical Grade Steel."
        response = self.client.post(reverse('product_edit', kwargs={'pk': self.product.id}), {
            'category': self.category.id,
            'name': self.product.name,
            'admin_code': '201',
            'price': '1299.00',
            'discount_price': '999.00',
            'stock': 10,
            'description': new_desc,
        })
        self.assertRedirects(response, reverse('adminpp_dashboard'))
        self.product.refresh_from_db()
        self.assertEqual(self.product.description, new_desc)

    @override_settings(ACTIVE_PAYMENT_GATEWAY='razorpay')
    @patch('store.views.get_razorpay_client')
    def test_checkout_post_stores_all_eight_address_fields(self, mock_get_client):
        """Checkout POST creates Order with all 8 fields: name, address, landmark, pincode, district, state, phone 1, phone 2."""
        mock_client = MagicMock()
        mock_client.order.create.return_value = {'id': 'rzp_order_mock_test', 'amount': 105400}
        mock_get_client.return_value = mock_client

        self.client.login(username='customer_test', password='Password123!')
        CartItem.objects.create(user=self.customer, product=self.product, quantity=1)

        payload = {
            'full_name': 'Rahul Sharma',
            'shipping_address': 'Flat 302, Palm Residency, 4th Cross Road',
            'landmark': 'Near Karuvissery Post Office',
            'pincode': '673010',
            'district': 'Kozhikode',
            'state': 'Kerala',
            'phone_number': '9876543210',
            'phone_number_2': '9123456789',
            'delivery_region': 'kerala',
            'payment_method': 'upi'
        }

        response = self.client.post(reverse('checkout'), payload)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['status'], 'success')

        order = Order.objects.get(id=data['db_order_id'])
        self.assertEqual(order.full_name, 'Rahul Sharma')
        self.assertEqual(order.shipping_address, 'Flat 302, Palm Residency, 4th Cross Road')
        self.assertEqual(order.landmark, 'Near Karuvissery Post Office')
        self.assertEqual(order.pincode, '673010')
        self.assertEqual(order.district, 'Kozhikode')
        self.assertEqual(order.state, 'Kerala')
        self.assertEqual(order.phone_number, '9876543210')
        self.assertEqual(order.phone_number_2, '9123456789')

        # Check formatted label includes all address parts
        label = order.formatted_shipping_label
        self.assertIn('Rahul Sharma', label)
        self.assertIn('Flat 302, Palm Residency', label)
        self.assertIn('Near Karuvissery Post Office', label)
        self.assertIn('Kozhikode, Kerala - 673010', label)
        self.assertIn('Mob: 9876543210 / 9123456789', label)

        # Mark order completed (simulating successful payment)
        order.payment_status = 'Completed'
        order.razorpay_payment_id = 'pay_test_rahul123'
        order.save()

        # Check admin orders page renders all details in default paid dispatch list
        self.client.login(username='admin_test', password='Password123!')
        admin_resp = self.client.get(reverse('adminpp_orders'))
        self.assertEqual(admin_resp.status_code, 200)
        self.assertContains(admin_resp, 'Rahul Sharma')
        self.assertContains(admin_resp, '9876543210')
        self.assertContains(admin_resp, '9123456789')
        self.assertContains(admin_resp, 'Near Karuvissery Post Office')
        self.assertContains(admin_resp, 'Kozhikode')
        self.assertContains(admin_resp, 'PIN: 673010')

    def test_checkout_renders_dedicated_upi_payment_method_and_no_card_wallet_options(self):
        """Checkout GET must render dedicated UPI payment option with app trust badges and no card/wallet radio buttons."""
        self.client.login(username='customer_test', password='Password123!')
        CartItem.objects.create(user=self.customer, product=self.product, quantity=1)
        resp = self.client.get(reverse('checkout'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'id="card_upi"')
        self.assertContains(resp, 'value="upi"')
        self.assertContains(resp, 'Google Pay')
        self.assertContains(resp, 'PhonePe')
        self.assertContains(resp, 'Paytm')
        self.assertContains(resp, 'QR Code')
        # Ensure card, netbanking, and wallet selectable options are removed
        self.assertNotContains(resp, 'id="method_card"')
        self.assertNotContains(resp, 'id="method_netbanking"')
        self.assertNotContains(resp, 'id="method_wallet"')


class AdminOrdersPaymentFilterAndFailureTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin = User.objects.create_superuser('admin_user', 'admin@ashas.in', 'Password123!')
        self.category = Category.objects.create(name="Chains")
        self.product = Product.objects.create(category=self.category, name="Silver Figaro Chain", price=850.00, stock=5)

        self.paid_order = Order.objects.create(
            full_name="Akshay Kumar",
            phone_number="9876543211",
            shipping_address="Calicut, Kerala",
            total_price=850.00,
            payment_status='Completed',
            razorpay_payment_id='pay_captured_999'
        )
        OrderItem.objects.create(order=self.paid_order, product=self.product, price=850.00, quantity=1)

        self.pending_order = Order.objects.create(
            full_name="Sneha Patil",
            phone_number="9876543212",
            shipping_address="Kochi, Kerala",
            total_price=850.00,
            payment_status='Pending'
        )
        OrderItem.objects.create(order=self.pending_order, product=self.product, price=850.00, quantity=1)

        self.failed_order = Order.objects.create(
            full_name="Deepak Verma",
            phone_number="9876543213",
            shipping_address="Bangalore, Karnataka",
            total_price=945.00,
            payment_status='Failed',
            tracking_notes="Gateway Notice: UPI bank decline"
        )
        OrderItem.objects.create(order=self.failed_order, product=self.product, price=850.00, quantity=1)

    def test_default_adminpp_orders_only_shows_paid_orders(self):
        """Default orders page MUST only display Completed (paid) orders."""
        self.client.login(username='admin_user', password='Password123!')
        response = self.client.get(reverse('adminpp_orders'))
        self.assertEqual(response.status_code, 200)

        # Check context
        self.assertEqual(response.context['payment_filter'], 'paid')
        self.assertEqual(response.context['paid_count'], 1)
        self.assertEqual(response.context['incomplete_count'], 2)
        self.assertEqual(response.context['all_count'], 3)

        # Order table items
        orders_in_view = list(response.context['orders'])
        self.assertIn(self.paid_order, orders_in_view)
        self.assertNotIn(self.pending_order, orders_in_view)
        self.assertNotIn(self.failed_order, orders_in_view)

        # HTML content
        self.assertContains(response, 'Akshay Kumar')
        self.assertContains(response, 'PAID (Captured)')
        self.assertNotContains(response, 'Sneha Patil')
        self.assertNotContains(response, 'Deepak Verma')

    def test_incomplete_checkouts_tab(self):
        """Incomplete tab displays pending and failed checkouts with WhatsApp follow up."""
        self.client.login(username='admin_user', password='Password123!')
        response = self.client.get(reverse('adminpp_orders') + '?payment=incomplete')
        self.assertEqual(response.status_code, 200)

        orders_in_view = list(response.context['orders'])
        self.assertNotIn(self.paid_order, orders_in_view)
        self.assertIn(self.pending_order, orders_in_view)
        self.assertIn(self.failed_order, orders_in_view)

        self.assertContains(response, 'Sneha Patil')
        self.assertContains(response, 'Deepak Verma')
        self.assertContains(response, 'WhatsApp Follow Up')
        self.assertContains(response, 'Dispatch Locked')

    def test_all_orders_tab(self):
        """All tab displays all orders regardless of payment status."""
        self.client.login(username='admin_user', password='Password123!')
        response = self.client.get(reverse('adminpp_orders') + '?payment=all')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context['orders']), 3)

    def test_quick_dispatch_blocked_for_unpaid_order(self):
        """Unpaid orders cannot be marked as dispatched."""
        self.client.login(username='admin_user', password='Password123!')
        response = self.client.post(reverse('adminpp_quick_dispatch', args=[self.pending_order.id]), HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(response.status_code, 400)
        data = response.json()
        self.assertEqual(data['status'], 'error')
        self.assertIn('Payment has not been captured', data['message'])

        self.pending_order.refresh_from_db()
        self.assertNotEqual(self.pending_order.shipping_status, 'Dispatched')

    def test_quick_dispatch_allowed_for_paid_order(self):
        """Paid orders can be marked dispatched."""
        self.client.login(username='admin_user', password='Password123!')
        response = self.client.post(reverse('adminpp_quick_dispatch', args=[self.paid_order.id]), HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['status'], 'success')

        self.paid_order.refresh_from_db()
        self.assertEqual(self.paid_order.shipping_status, 'Dispatched')

    def test_dispatched_section_tab(self):
        """Dispatched tab only shows orders that are completed and have dispatched status."""
        self.client.login(username='admin_user', password='Password123!')
        
        dispatched_order = Order.objects.create(
            full_name="Kavya Nair",
            phone_number="9876543299",
            shipping_address="Kozhikode, Kerala",
            total_price=1200.00,
            payment_status='Completed',
            razorpay_payment_id='pay_captured_888',
            shipping_status='Dispatched',
            tracking_id='ET998877665IN',
            carrier='India Post (Speed Post)'
        )
        OrderItem.objects.create(order=dispatched_order, product=self.product, price=1200.00, quantity=1)

        # Check default 'paid' view does NOT include dispatched order
        res_paid = self.client.get(reverse('adminpp_orders'))
        self.assertEqual(res_paid.status_code, 200)
        self.assertIn(self.paid_order, res_paid.context['orders'])
        self.assertNotIn(dispatched_order, res_paid.context['orders'])
        self.assertEqual(res_paid.context['dispatched_count'], 1)

        # Check '?payment=dispatched' view includes dispatched order and excludes pending/ready
        res_disp = self.client.get(reverse('adminpp_orders') + '?payment=dispatched')
        self.assertEqual(res_disp.status_code, 200)
        self.assertIn(dispatched_order, res_disp.context['orders'])
        self.assertNotIn(self.paid_order, res_disp.context['orders'])
        self.assertNotIn(self.pending_order, res_disp.context['orders'])

    def test_order_detail_view_and_dispatch_action(self):
        """Staff can view full order details page and mark order as dispatched."""
        self.client.login(username='admin_user', password='Password123!')
        url = reverse('adminpp_order_detail', args=[self.paid_order.id])
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'Order #')
        self.assertContains(res, 'Akshay Kumar')
        self.assertContains(res, 'Silver Figaro Chain')

        # Post quick_dispatch from order detail page
        post_res = self.client.post(url, {'action': 'quick_dispatch'}, follow=True)
        self.assertEqual(post_res.status_code, 200)
        self.paid_order.refresh_from_db()
        self.assertEqual(self.paid_order.shipping_status, 'Dispatched')

        # Now verify that self.paid_order has moved out of ready-to-dispatch queue
        res_paid = self.client.get(reverse('adminpp_orders'))
        self.assertNotIn(self.paid_order, res_paid.context['orders'])
        res_disp = self.client.get(reverse('adminpp_orders') + '?payment=dispatched')
        self.assertIn(self.paid_order, res_disp.context['orders'])

    def test_order_detail_view_update_tracking(self):
        """Staff can update tracking info from order detail page."""
        self.client.login(username='admin_user', password='Password123!')
        url = reverse('adminpp_order_detail', args=[self.paid_order.id])
        post_res = self.client.post(url, {
            'action': 'update_tracking',
            'tracking_id': 'SP123456789IN',
            'carrier': 'India Post (Speed Post)',
            'shipping_status': 'Dispatched',
            'tracking_notes': 'Handed over at Karuvissery Post Office'
        }, follow=True)
        self.assertEqual(post_res.status_code, 200)
        self.paid_order.refresh_from_db()
        self.assertEqual(self.paid_order.tracking_id, 'SP123456789IN')
        self.assertEqual(self.paid_order.shipping_status, 'Dispatched')
        self.assertEqual(self.paid_order.tracking_notes, 'Handed over at Karuvissery Post Office')

    def test_checkout_payment_failed_endpoint(self):
        """checkout_payment_failed endpoint marks order as Failed with notes."""
        payload = {
            'db_order_id': self.pending_order.id,
            'error_code': 'BAD_REQUEST_ERROR',
            'error_description': 'Customer bank declined UPI debit',
            'reason': 'Bank Technical Error'
        }
        response = self.client.post(
            reverse('checkout_payment_failed'),
            data=json.dumps(payload),
            content_type='application/json'
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'success')

        self.pending_order.refresh_from_db()
        self.assertEqual(self.pending_order.payment_status, 'Failed')
        self.assertIn('Customer bank declined UPI debit', self.pending_order.tracking_notes)

    def test_whatsapp_recovery_url(self):
        """WhatsApp recovery URL generates a personalized recovery message."""
        url = self.pending_order.whatsapp_recovery_url
        self.assertIn('wa.me/919876543212', url)
        self.assertIn('Sneha%20Patil', url)
        self.assertIn('Helpline', url)

    @patch('store.views.get_razorpay_client')
    def test_reconcile_razorpay_orders_auto_confirms_paid_order(self, mock_client_getter):
        """reconcile_razorpay_orders matches captured payments from Razorpay API and marks order Completed."""
        mock_client = MagicMock()
        mock_client.payment.all.return_value = {
            'items': [
                {
                    'id': 'pay_reconcile_test_123',
                    'amount': 85000,
                    'status': 'captured',
                    'order_id': 'order_rzp_mock_pending',
                    'notes': {'order_id': str(self.pending_order.id)}
                }
            ]
        }
        mock_client_getter.return_value = mock_client

        from store.views import reconcile_razorpay_orders
        synced = reconcile_razorpay_orders()
        self.assertEqual(len(synced), 1)

        self.pending_order.refresh_from_db()
        self.assertEqual(self.pending_order.payment_status, 'Completed')
        self.assertEqual(self.pending_order.razorpay_payment_id, 'pay_reconcile_test_123')

    @patch('store.views.get_razorpay_client')
    def test_adminpp_reconcile_order_view(self, mock_client_getter):
        """adminpp_reconcile_order endpoint queries Razorpay and reconciles a specific order."""
        mock_client = MagicMock()
        mock_client.order.payments.return_value = {
            'items': [
                {
                    'id': 'pay_single_reconcile_456',
                    'amount': 85000,
                    'status': 'captured'
                }
            ]
        }
        mock_client_getter.return_value = mock_client

        self.pending_order.razorpay_order_id = 'order_rzp_single_test'
        self.pending_order.save()

        self.client.login(username='admin_user', password='Password123!')
        response = self.client.get(reverse('adminpp_reconcile_order', args=[self.pending_order.id]), HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'success')

        self.pending_order.refresh_from_db()
        self.assertEqual(self.pending_order.payment_status, 'Completed')
        self.assertEqual(self.pending_order.razorpay_payment_id, 'pay_single_reconcile_456')

    @patch('store.views.get_razorpay_client')
    def test_webhook_payment_authorized_auto_refunds_if_capture_fails(self, mock_client_getter):
        """Webhook auto-refunds customer immediately if payment is authorized but capture fails."""
        mock_client = MagicMock()
        mock_client.payment.capture.side_effect = Exception("Razorpay capture declined: timeout")
        mock_client.payment.refund.return_value = {
            'id': 'rfnd_auto_fail_789',
            'amount': 85000,
            'status': 'processed'
        }
        mock_client_getter.return_value = mock_client

        initial_stock = self.product.stock
        payload = {
            'event': 'payment.authorized',
            'payload': {
                'payment': {
                    'entity': {
                        'id': 'pay_auth_fail_123',
                        'amount': 85000,
                        'status': 'authorized',
                        'notes': {'order_id': str(self.pending_order.id)}
                    }
                }
            }
        }
        response = self.client.post(
            reverse('razorpay_webhook'),
            data=json.dumps(payload),
            content_type='application/json'
        )
        self.assertEqual(response.status_code, 200)
        mock_client.payment.capture.assert_called_once()
        mock_client.payment.refund.assert_called_once()

        self.pending_order.refresh_from_db()
        # Order is NOT completed because payment failed to capture
        self.assertEqual(self.pending_order.payment_status, 'Refunded')
        self.assertEqual(self.pending_order.razorpay_refund_id, 'rfnd_auto_fail_789')
        self.assertIn("Auto-refunded: Gateway failed to capture", self.pending_order.refund_notes)

        # Inventory is NOT deducted
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, initial_stock)

    @patch('store.views.get_razorpay_client')
    def test_webhook_payment_captured_places_order_and_deducts_stock(self, mock_client_getter):
        """Only when payment is captured does order get marked Completed and stock deducted."""
        mock_client = MagicMock()
        mock_client_getter.return_value = mock_client

        initial_stock = self.product.stock
        payload = {
            'event': 'payment.captured',
            'payload': {
                'payment': {
                    'entity': {
                        'id': 'pay_captured_live_999',
                        'amount': 85000,
                        'status': 'captured',
                        'notes': {'order_id': str(self.pending_order.id)}
                    }
                }
            }
        }
        response = self.client.post(
            reverse('razorpay_webhook'),
            data=json.dumps(payload),
            content_type='application/json'
        )
        self.assertEqual(response.status_code, 200)

        self.pending_order.refresh_from_db()
        self.assertEqual(self.pending_order.payment_status, 'Completed')
        self.assertEqual(self.pending_order.razorpay_payment_id, 'pay_captured_live_999')

        # Stock deducted on capture
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, initial_stock - 1)

    @patch('store.views.get_razorpay_client')
    def test_adminpp_reconcile_order_auto_refunds_if_authorized_capture_fails(self, mock_client_getter):
        """If order is authorized in Razorpay but capture fails, reconciler auto-refunds customer."""
        mock_client = MagicMock()
        mock_client.order.payments.return_value = {
            'items': [
                {
                    'id': 'pay_auth_reconcile_fail',
                    'amount': 85000,
                    'status': 'authorized'
                }
            ]
        }
        mock_client.payment.capture.side_effect = Exception("Gateway capture failure")
        mock_client.payment.refund.return_value = {
            'id': 'rfnd_reconcile_fail_111',
            'amount': 85000
        }
        mock_client_getter.return_value = mock_client

        self.pending_order.razorpay_order_id = 'order_rzp_reconcile_fail'
        self.pending_order.save()

        self.client.login(username='admin_user', password='Password123!')
        response = self.client.get(
            reverse('adminpp_reconcile_order', args=[self.pending_order.id]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'refunded')

        self.pending_order.refresh_from_db()
        self.assertEqual(self.pending_order.payment_status, 'Refunded')
        self.assertEqual(self.pending_order.razorpay_refund_id, 'rfnd_reconcile_fail_111')


class UpiQrAndStatusPollingTests(TestCase):
    def setUp(self):
        self.category = Category.objects.create(name="Accessories", slug="accessories")
        self.product = Product.objects.create(
            category=self.category,
            name="Silk Scrunchie",
            price=150.00,
            stock=10
        )
        self.user = User.objects.create_user(
            username="qr_tester",
            email="qr_tester@example.com",
            password="Password123!"
        )
        self.client.login(username="qr_tester", password="Password123!")

    @override_settings(ACTIVE_PAYMENT_GATEWAY='razorpay')
    @patch('store.views.get_razorpay_client')
    def test_checkout_post_returns_qr_code_and_payment_link(self, mock_client_getter):
        """Checkout POST creates a payment link and returns dynamic QR URL and short link URL."""
        mock_client = MagicMock()
        mock_client.order.create.return_value = {'id': 'order_rzp_mock_qr_123', 'amount': 20500}
        mock_client.payment_link.create.return_value = {
            'id': 'plink_mock_qr_789',
            'short_url': 'https://rzp.io/rzp/mockQrLink',
            'status': 'created'
        }
        mock_client_getter.return_value = mock_client

        CartItem.objects.create(user=self.user, product=self.product, quantity=1)

        res = self.client.post(reverse('checkout'), {
            'full_name': 'QR User',
            'shipping_address': 'Calicut Beach',
            'pincode': '673001',
            'district': 'Kozhikode',
            'state': 'Kerala',
            'phone_number': '9876543210',
            'delivery_region': 'kerala',
            'payment_method': 'upi'
        })
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data['status'], 'success')
        self.assertEqual(data['payment_link_url'], 'https://rzp.io/rzp/mockQrLink')
        self.assertIn('create-qr-code', data['qr_code_url'])
        self.assertIn('https%3A//rzp.io/rzp/mockQrLink', data['qr_code_url'])

        order = Order.objects.get(id=data['db_order_id'])
        self.assertEqual(order.razorpay_payment_link_id, 'plink_mock_qr_789')

    @patch('store.views.get_razorpay_client')
    def test_checkout_order_status_completed_on_order_capture(self, mock_client_getter):
        """Status endpoint captures order payment, marks order Completed, and reduces stock."""
        mock_client = MagicMock()
        mock_client.order.payments.return_value = {
            'items': [
                {
                    'id': 'pay_captured_order_111',
                    'status': 'captured',
                    'amount': 20500
                }
            ]
        }
        mock_client_getter.return_value = mock_client

        order = Order.objects.create(
            user=self.user,
            full_name="QR User",
            phone_number="9876543210",
            shipping_address="Calicut",
            total_price=205.00,
            razorpay_order_id="order_rzp_mock_capture_111",
            payment_status="Pending"
        )
        OrderItem.objects.create(order=order, product=self.product, price=150.00, quantity=2)

        initial_stock = self.product.stock
        res = self.client.get(reverse('checkout_order_status', args=[order.id]))
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data['status'], 'completed')
        self.assertIn('redirect_url', data)

        order.refresh_from_db()
        self.assertEqual(order.payment_status, 'Completed')
        self.assertEqual(order.razorpay_payment_id, 'pay_captured_order_111')

        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, initial_stock - 2)

    @patch('store.views.get_razorpay_client')
    def test_checkout_order_status_completed_on_payment_link_capture(self, mock_client_getter):
        """Status endpoint verifies payment captured via on-screen QR / Payment Link."""
        mock_client = MagicMock()
        mock_client.order.payments.return_value = {'items': []}
        mock_client.payment_link.fetch.return_value = {
            'id': 'plink_mock_captured_222',
            'status': 'paid',
            'amount_paid': 20500,
            'payments': [{'payment_id': 'pay_captured_qr_999', 'status': 'captured'}]
        }
        mock_client_getter.return_value = mock_client

        order = Order.objects.create(
            user=self.user,
            full_name="QR User",
            phone_number="9876543210",
            shipping_address="Calicut",
            total_price=205.00,
            razorpay_order_id="order_rzp_mock_plink_222",
            razorpay_payment_link_id="plink_mock_captured_222",
            payment_status="Pending"
        )
        OrderItem.objects.create(order=order, product=self.product, price=150.00, quantity=1)

        initial_stock = self.product.stock
        res = self.client.get(reverse('checkout_order_status', args=[order.id]))
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data['status'], 'completed')

        order.refresh_from_db()
        self.assertEqual(order.payment_status, 'Completed')
        self.assertEqual(order.razorpay_payment_id, 'pay_captured_qr_999')

        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, initial_stock - 1)

    def test_checkout_order_status_not_found(self):
        """Status endpoint returns 404 for invalid order id."""
        res = self.client.get(reverse('checkout_order_status', args=[999999]))
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.json()['status'], 'not_found')


class DynamicCategoryAndProductCreationTests(TestCase):
    def setUp(self):
        self.staff_user = User.objects.create_user(
            username='admin_catalog',
            email='admin_cat@ashasstore.in',
            password='AdminPassword123!',
            is_staff=True
        )

    def test_admin_adds_category_and_products_flow(self):
        """
        When admin adds a category through forms:
        1. Category automatically renders in index page category showcase.
        2. When products are added using that category, clicking that category leads to a
           category page that displays the products in luxury grid just like chains and shades.
        3. If category has no image, it dynamically falls back to the product's image on index page.
        """
        self.client.login(username='admin_catalog', password='AdminPassword123!')

        # 1. Admin adds new category via category_add form
        cat_response = self.client.post(reverse('category_add'), {
            'name': 'Silver Pendants',
            'description': 'Handcrafted gothic silver pendants and mystical amulets.'
        })
        self.assertRedirects(cat_response, reverse('adminpp_dashboard'))

        cat = Category.objects.get(name='Silver Pendants')
        self.assertEqual(cat.slug, 'silver-pendants')

        # 2. Check homepage renders this category in category showcase automatically
        home_resp = self.client.get(reverse('home'))
        self.assertEqual(home_resp.status_code, 200)
        self.assertContains(home_resp, 'Silver Pendants')
        self.assertContains(home_resp, reverse('category_detail', kwargs={'slug': 'silver-pendants'}))

        # 3. Before products added, category page loads gracefully with empty state
        cat_resp_empty = self.client.get(reverse('category_detail', kwargs={'slug': 'silver-pendants'}))
        self.assertEqual(cat_resp_empty.status_code, 200)
        self.assertContains(cat_resp_empty, 'SILVER PENDANTS')
        self.assertContains(cat_resp_empty, 'NEW ARRIVALS DROPPING SOON')

        # 4. Admin adds product under this new category
        prod_resp = self.client.post(reverse('product_add'), {
            'category': cat.id,
            'name': 'Obsidian Cross Pendant',
            'admin_code': '9901',
            'price': '1899.00',
            'discount_price': '1499.00',
            'stock': 8,
            'image_url': 'https://example.com/obsidian_pendant.webp',
            'description': 'Metallic pendant with black resin accent.'
        })
        self.assertRedirects(prod_resp, reverse('adminpp_dashboard'))

        prod = Product.objects.get(name='Obsidian Cross Pendant')
        self.assertEqual(prod.category, cat)

        # 5. Category display_image now automatically reflects the product's image
        self.assertEqual(cat.display_image, 'https://example.com/obsidian_pendant.webp')

        # 6. Index page category session automatically renders the product's image for this category
        home_resp_updated = self.client.get(reverse('home'))
        self.assertContains(home_resp_updated, 'https://example.com/obsidian_pendant.webp')
        self.assertContains(home_resp_updated, 'Silver Pendants')

        # 7. Category page now renders luxury-product-grid with the product just like chains/shades
        cat_resp_products = self.client.get(reverse('category_detail', kwargs={'slug': 'silver-pendants'}))
        self.assertEqual(cat_resp_products.status_code, 200)
        self.assertContains(cat_resp_products, 'SILVER PENDANTS')
        self.assertContains(cat_resp_products, 'luxury-product-grid')
        self.assertContains(cat_resp_products, 'Obsidian Cross Pendant')
        self.assertContains(cat_resp_products, 'RS. 1499.00')
        self.assertContains(cat_resp_products, 'RS. 1899.00')
        self.assertContains(cat_resp_products, '1 ITEM')
        self.assertContains(cat_resp_products, 'https://example.com/obsidian_pendant.webp')
        self.assertContains(cat_resp_products, 'ajax-add-to-bag')
        self.assertContains(cat_resp_products, 'Handcrafted gothic silver pendants')

    def test_synonym_does_not_hijack_direct_category(self):
        """User-created category named 'Accessories' or 'Tribal' displays its own products, not Rings/Chains."""
        cat_accessories = Category.objects.create(name='Accessories', slug='accessories')
        prod = Product.objects.create(
            category=cat_accessories,
            name='Leather Belt Loop Accent',
            price=499.00,
            stock=10,
            image_url='https://example.com/belt_loop.webp'
        )

        resp = self.client.get(reverse('category_detail', kwargs={'slug': 'accessories'}))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context['category'], cat_accessories)
        self.assertContains(resp, 'Leather Belt Loop Accent')
        self.assertNotContains(resp, 'Wolf Head Ring')


class ProductSizeChartTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.staff_user = User.objects.create_user(
            username='staff_admin',
            password='Password123!',
            is_staff=True
        )
        self.client.login(username='staff_admin', password='Password123!')
        self.category = Category.objects.create(name='Apparel', slug='apparel', has_sizes=True)
        self.jewel_category = Category.objects.create(name='Jewelry', slug='jewelry', has_sizes=False)

    def test_product_created_without_size_chart(self):
        """When adding a product with size chart disabled, no sizes are saved and product page does not display size chart."""
        post_data = {
            'category': self.category.id,
            'name': 'Casual Cotton Tee',
            'price': '799.00',
            'stock': '15',
            # has_size_chart is omitted/False
        }
        resp = self.client.post(reverse('product_add'), data=post_data, follow=True)
        self.assertEqual(resp.status_code, 200)

        product = Product.objects.get(name='Casual Cotton Tee')
        self.assertFalse(product.has_size_chart)
        self.assertFalse(product.has_sizes)
        self.assertEqual(product.sizes.count(), 0)

        # Check product detail page: no size chart trigger, no size chart modal, no size picker
        pdp_resp = self.client.get(reverse('product_detail', kwargs={'pk': product.id}))
        self.assertEqual(pdp_resp.status_code, 200)
        self.assertNotContains(pdp_resp, 'id="pdpOpenSizeChartBtn"')
        self.assertNotContains(pdp_resp, 'id="sizeChartModal"')
        self.assertNotContains(pdp_resp, 'id="pdpSizeSection"')
        self.assertNotContains(pdp_resp, 'SELECT SIZE')

    def test_product_created_with_size_chart(self):
        """When adding a product with size chart enabled, sizes are saved and product page displays size chart and selector."""
        post_data = {
            'category': self.category.id,
            'name': 'Gothic Oversized Hoodie',
            'price': '1499.00',
            'stock': '0',
            'has_size_chart': 'on',
            'size_stock_S': '4',
            'size_stock_M': '6',
            'size_stock_L': '8',
            'size_stock_XL': '2',
            'size_chart_url': 'https://example.com/custom_hoodie_chart.webp'
        }
        resp = self.client.post(reverse('product_add'), data=post_data, follow=True)
        self.assertEqual(resp.status_code, 200)

        product = Product.objects.get(name='Gothic Oversized Hoodie')
        self.assertTrue(product.has_size_chart)
        self.assertTrue(product.has_sizes)
        self.assertEqual(product.stock, 20)  # 4+6+8+2

        # Check product detail page: size chart trigger and modal are present
        pdp_resp = self.client.get(reverse('product_detail', kwargs={'pk': product.id}))
        self.assertEqual(pdp_resp.status_code, 200)
        self.assertContains(pdp_resp, 'id="pdpOpenSizeChartBtn"')
        self.assertContains(pdp_resp, 'id="sizeChartModal"')
        self.assertContains(pdp_resp, 'id="pdpSizeSection"')
        self.assertContains(pdp_resp, 'SELECT SIZE')
        self.assertContains(pdp_resp, 'https://example.com/custom_hoodie_chart.webp')

    def test_disabling_size_chart_removes_it_from_product_page(self):
        """Editing a product to disable size chart removes size variants and size chart from product page."""
        product = Product.objects.create(
            category=self.category,
            name='Graphic Tee',
            price=899.00,
            stock=10,
            has_size_chart=True
        )
        ProductSize.objects.create(product=product, size='M', stock=5)
        ProductSize.objects.create(product=product, size='L', stock=5)

        # Confirm size chart displays currently
        resp1 = self.client.get(reverse('product_detail', kwargs={'pk': product.id}))
        self.assertContains(resp1, 'id="pdpOpenSizeChartBtn"')

        # Edit product to turn off has_size_chart
        post_data = {
            'category': self.category.id,
            'name': 'Graphic Tee',
            'price': '899.00',
            'stock': '12',
            # has_size_chart omitted (disabled)
        }
        edit_resp = self.client.post(reverse('product_edit', kwargs={'pk': product.id}), data=post_data, follow=True)
        self.assertEqual(edit_resp.status_code, 200)

        product.refresh_from_db()
        self.assertFalse(product.has_size_chart)
        self.assertFalse(product.has_sizes)
        self.assertEqual(product.sizes.count(), 0)

        # Product detail page must NO longer have size chart
        resp2 = self.client.get(reverse('product_detail', kwargs={'pk': product.id}))
        self.assertNotContains(resp2, 'id="pdpOpenSizeChartBtn"')
        self.assertNotContains(resp2, 'id="sizeChartModal"')
        self.assertNotContains(resp2, 'id="pdpSizeSection"')


@override_settings(ACTIVE_PAYMENT_GATEWAY='ekqr', EKQR_API_KEY='test-ekqr-key')
class EkQRPaymentAndFullSiteTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.category = Category.objects.create(name="Chains", slug="chains")
        self.product = Product.objects.create(
            category=self.category,
            name="Obsidian Chain",
            price=999.00,
            stock=10,
            is_trending=True
        )
        self.buyer = User.objects.create_user(
            username="ekqr_buyer",
            email="ekqr_buyer@example.com",
            password="BuyerPass123!"
        )
        self.admin = User.objects.create_superuser(
            username="ekqr_admin",
            email="ekqr_admin@ashasstore.in",
            password="AdminPass123!"
        )

    @patch('requests.post')
    def test_ekqr_checkout_webhook_and_admin_visibility(self, mock_post):
        """EkQR checkout -> webhook confirmation -> stock deducted once -> visible in admin Ready to Dispatch."""
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            'status': True,
            'data': {
                'order_id': 9001,
                'payment_url': 'https://merchant.ekqr.in/pay/test9001',
                'upi_intent': {'bhim_link': 'upi://pay?...'}
            }
        }
        mock_post.return_value = mock_resp

        self.client.login(username='ekqr_buyer', password='BuyerPass123!')
        CartItem.objects.create(user=self.buyer, product=self.product, quantity=2)

        res = self.client.post(reverse('checkout'), {
            'full_name': 'Kiran Raj',
            'shipping_address': 'MG Road, Kozhikode',
            'pincode': '673001',
            'district': 'Kozhikode',
            'state': 'Kerala',
            'phone_number': '9876543210',
            'delivery_region': 'kerala',
        })
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data['status'], 'success')
        self.assertEqual(data['gateway'], 'ekqr')
        self.assertEqual(data['payment_url'], 'https://merchant.ekqr.in/pay/test9001')

        order = Order.objects.get(id=data['order_id'])
        self.assertEqual(order.payment_gateway, 'ekqr')
        self.assertEqual(order.payment_status, 'Pending')
        self.assertTrue(order.razorpay_order_id.startswith(f"ASHAS_{order.id}_"))

        # Simulate EkQR async webhook notification (nested JSON payload)
        wh_payload = {
            'status': True,
            'data': {
                'client_txn_id': order.razorpay_order_id,
                'status': 'success',
                'upi_txn_id': '435198765432'
            }
        }
        wh_res = self.client.post(
            reverse('upigateway_webhook'),
            data=json.dumps(wh_payload),
            content_type='application/json'
        )
        self.assertEqual(wh_res.status_code, 200)

        # Duplicate webhook call should be idempotent (no double stock deduction)
        self.client.post(
            reverse('upigateway_webhook'),
            data=json.dumps(wh_payload),
            content_type='application/json'
        )

        order.refresh_from_db()
        self.assertEqual(order.payment_status, 'Completed')
        self.assertEqual(order.upi_utr, '435198765432')
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 8)  # 10 - 2 = 8
        self.assertEqual(CartItem.objects.filter(user=self.buyer).count(), 0)

        # Admin opens /adminpp/orders/ -> order MUST appear in Ready to Dispatch!
        self.client.login(username='ekqr_admin', password='AdminPass123!')
        admin_res = self.client.get(reverse('adminpp_orders'))
        self.assertEqual(admin_res.status_code, 200)
        self.assertIn(order, list(admin_res.context['orders']))
        self.assertContains(admin_res, 'Kiran Raj')
        self.assertContains(admin_res, '435198765432')

    @patch('requests.post')
    def test_adminpp_orders_auto_reconciles_missed_ekqr_payment(self, mock_post):
        """If webhook missed and user closed browser after paying EkQR, admin opening /adminpp/orders/ auto-confirms it."""
        order = Order.objects.create(
            user=self.buyer,
            full_name='Meera Nair',
            phone_number='9876500001',
            shipping_address='Thrissur, Kerala',
            total_price=1054.00,
            payment_gateway='ekqr',
            razorpay_order_id='ASHAS_TEST_999',
            payment_status='Pending'
        )
        OrderItem.objects.create(order=order, product=self.product, price=999.00, quantity=1)
        CartItem.objects.create(user=self.buyer, product=self.product, quantity=1)

        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            'status': True,
            'data': {
                'status': 'success',
                'upi_txn_id': '555666777888'
            }
        }
        mock_post.return_value = mock_resp

        self.client.login(username='ekqr_admin', password='AdminPass123!')
        admin_res = self.client.get(reverse('adminpp_orders'))
        self.assertEqual(admin_res.status_code, 200)

        order.refresh_from_db()
        self.assertEqual(order.payment_status, 'Completed')
        self.assertEqual(order.upi_utr, '555666777888')
        self.assertIn(order, list(admin_res.context['orders']))
        self.assertContains(admin_res, 'Meera Nair')
        self.assertEqual(CartItem.objects.filter(user=self.buyer).count(), 0)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 9)

    @patch('requests.post')
    def test_ekqr_timezone_uses_ist_localdate_near_midnight(self, mock_post):
        """Orders created at 01:00 IST (19:30 UTC previous day) must query EkQR with IST date."""
        order = Order.objects.create(
            user=self.buyer,
            full_name='Night Buyer',
            phone_number='9876511111',
            shipping_address='Kochi',
            total_price=999.00,
            payment_gateway='ekqr',
            payment_status='Pending'
        )
        # 2026-12-09 19:30 UTC == 2026-12-10 01:00 IST
        utc_dt = datetime(2026, 12, 9, 19, 30, 0, tzinfo=dt_timezone.utc)
        Order.objects.filter(id=order.id).update(created_at=utc_dt)
        order.refresh_from_db()

        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            'status': True,
            'data': {'status': 'success', 'upi_txn_id': 'IST_UTR_01'}
        }
        mock_post.return_value = mock_resp

        from store.views import check_ekqr_order_status
        ok, utr, _ = check_ekqr_order_status(order)
        self.assertTrue(ok)
        self.assertEqual(utr, 'IST_UTR_01')
        called_payload = mock_post.call_args[1]['json']
        self.assertEqual(called_payload['txn_date'], '10-12-2026')

    @patch('requests.post')
    def test_checkout_order_status_saves_ekqr_upi_utr(self, mock_post):
        """Polling /checkout/status/<id>/ for EkQR saves upi_utr cleanly and clears cart."""
        order = Order.objects.create(
            user=self.buyer,
            full_name='Poll Buyer',
            phone_number='9876522222',
            shipping_address='Calicut',
            total_price=999.00,
            payment_gateway='ekqr',
            payment_status='Pending'
        )
        OrderItem.objects.create(order=order, product=self.product, price=999.00, quantity=1)
        CartItem.objects.create(user=self.buyer, product=self.product, quantity=1)

        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            'status': True,
            'data': {'status': 'success', 'upi_txn_id': 'POLL_UTR_777'}
        }
        mock_post.return_value = mock_resp

        self.client.login(username='ekqr_buyer', password='BuyerPass123!')
        res = self.client.get(reverse('checkout_order_status', args=[order.id]))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['status'], 'completed')

        order.refresh_from_db()
        self.assertEqual(order.payment_status, 'Completed')
        self.assertEqual(order.upi_utr, 'POLL_UTR_777')
        self.assertEqual(CartItem.objects.filter(user=self.buyer).count(), 0)

    def test_upigateway_webhook_marks_failed_payment_with_reason(self):
        """Failed UPI payment webhook records Failed status and failure reason for admin WhatsApp recovery."""
        order = Order.objects.create(
            user=self.buyer,
            full_name='Fail Buyer',
            phone_number='9876533333',
            shipping_address='Kannur',
            total_price=999.00,
            payment_gateway='ekqr',
            razorpay_order_id='ASHAS_FAIL_101',
            payment_status='Pending'
        )
        res = self.client.post(
            reverse('upigateway_webhook'),
            data=json.dumps({
                'client_txn_id': 'ASHAS_FAIL_101',
                'status': 'failure',
                'remark': 'Cancelled by customer in Google Pay'
            }),
            content_type='application/json'
        )
        self.assertEqual(res.status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.payment_status, 'Failed')
        self.assertIn('Cancelled by customer in Google Pay', order.tracking_notes)

    def test_order_confirmation_defines_open_gpay_and_handles_pending_ekqr(self):
        """Order confirmation page defines openConfirmationGooglePay and distinguishes pending EkQR from paid."""
        order = Order.objects.create(
            user=self.buyer,
            full_name='Confirm Test',
            phone_number='9876544444',
            shipping_address='Kozhikode',
            total_price=999.00,
            payment_gateway='ekqr',
            payment_status='Pending'
        )
        with patch('store.views.check_ekqr_order_status', return_value=(False, None, {})):
            res = self.client.get(reverse('order_confirmation', args=[order.id]))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'function openConfirmationGooglePay()')
        self.assertContains(res, 'Confirming Your UPI Payment')
        self.assertNotContains(res, 'Order Placed Successfully!')

    def test_register_does_not_double_guest_cart_quantity(self):
        """Guest buying 1 item and registering must keep cart quantity at 1, not 2."""
        self.client.get(reverse('add_to_cart', args=[self.product.id]))
        reg_res = self.client.post(reverse('register'), {
            'username': 'fresh_buyer',
            'email': 'fresh_buyer@example.com',
            'phone_number': '9876555555',
            'password': 'StrongPass123!',
            'confirm_password': 'StrongPass123!',
            'next': '/checkout/'
        })
        self.assertEqual(reg_res.status_code, 302)
        new_user = User.objects.get(username='fresh_buyer')
        ci = CartItem.objects.get(user=new_user, product=self.product)
        self.assertEqual(ci.quantity, 1)

    def test_all_public_and_admin_website_routes_healthy(self):
        """Smoke test every public, SEO, auth, and admin route across the website."""
        public_urls = [
            reverse('home'),
            reverse('category_detail', args=['chains']),
            reverse('category_detail', args=['all']),
            reverse('product_detail', args=[self.product.id]),
            reverse('cart'),
            reverse('login'),
            reverse('register'),
            reverse('forgot_password'),
            reverse('about'),
            reverse('terms'),
            reverse('privacy'),
            reverse('refund_policy'),
            reverse('shipping_policy'),
            reverse('contact'),
            reverse('robots_txt'),
            reverse('sitemap_xml'),
            reverse('ping'),
            reverse('health'),
        ]
        for url in public_urls:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, f"Public URL failed: {url} -> {resp.status_code}")

        # Staff admin routes
        self.client.login(username='ekqr_admin', password='AdminPass123!')
        admin_urls = [
            reverse('adminpp_dashboard'),
            reverse('adminpp_orders'),
            reverse('adminpp_orders') + '?payment=incomplete',
            reverse('adminpp_orders') + '?payment=dispatched',
            reverse('adminpp_orders') + '?payment=all',
            reverse('category_add'),
            reverse('product_add'),
        ]
        for url in admin_urls:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, f"Admin URL failed: {url} -> {resp.status_code}")














