import tempfile
import unittest
from pathlib import Path

from menu import screen
from stars import CHECKOUT_SECONDS, CURRENCY, PRICE, TestOrders


KEY = bytes(range(32))


class StarsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'test.sqlite3'
        self.now = 100
        self.orders = TestOrders(self.path, key=KEY, clock=lambda: self.now)
        self.payload = self.orders.create(123)

    def test_payment_checks_owner_price_currency_and_freshness(self):
        self.assertEqual((CURRENCY, PRICE), ('XTR', 15))
        for payload, owner, currency, amount in [
            ('wrong', 123, 'XTR', 15),
            (self.payload, 456, 'XTR', 15),
            (self.payload, 123, 'USD', 15),
            (self.payload, 123, 'XTR', 14),
        ]:
            with self.subTest(owner=owner, currency=currency, amount=amount):
                self.assertFalse(self.orders.authorize(payload, owner, currency, amount, 'checkout'))
        self.now += CHECKOUT_SECONDS
        self.assertFalse(self.orders.authorize(self.payload, 123, 'XTR', 15, 'checkout'))

    def test_success_requires_checkout_and_is_idempotent_across_restarts(self):
        args = (self.payload, 123, 'XTR', 15, 'charge')
        self.assertEqual(self.orders.record(*args), 'invalid')
        self.assertTrue(self.orders.authorize(*args[:4], 'checkout'))
        self.assertTrue(self.orders.authorize(*args[:4], 'checkout'))
        self.assertFalse(self.orders.authorize(*args[:4], 'another-checkout'))
        self.assertEqual(self.orders.record(*args), 'paid')
        reopened = TestOrders(self.path, key=KEY, clock=lambda: self.now)
        self.assertEqual(reopened.record(*args), 'duplicate')
        self.assertFalse(reopened.authorize(*args[:4], 'checkout'))

    def test_charge_id_cannot_be_used_for_two_invoices(self):
        second = self.orders.create(123)
        for index, payload in enumerate((self.payload, second)):
            self.assertTrue(self.orders.authorize(payload, 123, 'XTR', 15, f'checkout-{index}'))
        self.assertEqual(self.orders.record(self.payload, 123, 'XTR', 15, 'charge'), 'paid')
        self.assertEqual(self.orders.record(second, 123, 'XTR', 15, 'charge'), 'invalid')


class MenuTests(unittest.TestCase):
    def actions(self, name, **settings):
        _, markup = screen(name, '329331769', **settings)
        return [button.callback_data for row in markup.inline_keyboard for button in row]

    def test_home_and_pass_can_be_navigated_without_commands(self):
        self.assertEqual(self.actions('home'), ['hy:pass', 'hy:profile', 'hy:help', 'hy:privacy', 'hy:terms'])
        self.assertEqual(self.actions('pass'), ['hy:link', 'hy:home'])
        self.assertNotIn('hy:link', self.actions('pass', linked='42'))
        self.assertNotIn('hy:link', self.actions('profile', linked='42'))

    def test_test_invoice_is_hidden_by_default(self):
        self.assertNotIn('hy:invoice', self.actions('pass'))
        self.assertEqual(self.actions('pass', test_checkout=True), ['hy:invoice', 'hy:home'])
