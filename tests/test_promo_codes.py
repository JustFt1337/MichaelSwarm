import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from pass_orders import PassOrders, OrderError
from promo_codes import PromoError
from pass_payments import PassPayments
from menu import screen
from roblox_login import page


class PromoTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = 1800000000.0
        self.path = Path(self.temp.name)/"orders.sqlite3"
        self.store = PassOrders(self.path,key=b"p"*32,clock=lambda:self.now)

    def test_free_key_atomic_and_not_payment(self):
        pid,code = self.store.generate_promo("free-ms")
        self.assertRegex(code,r"^FREE-MS-[0-9A-F]{24}$")
        self.assertNotIn(code.encode(),self.path.read_bytes())
        kind,oid,percent = self.store.redeem_promo(10,"20",code)
        self.assertEqual(kind,"free-ms")
        item = self.store.get(oid)
        self.assertEqual(item["kind"],"activation")
        self.assertEqual(item["amount"],0)
        self.assertIsNone(item["charge"])
        with self.assertRaises(PromoError):
            self.store.redeem_promo(11,"21",code)
        self.assertIsNone(self.store.transition(oid,{"reward_ready"},"refunding"))
        self.assertEqual(self.store.record(oid,10,"XTR",0,"fake"),"invalid")
        self.assertIsNotNone(self.store.begin_delivery(oid))
        self.store.transition(oid,{"delivering"},"granted")
        self.assertEqual(self.store.referral_progress(10,"20"),0)
        self.assertFalse(self.store.chat_blocked("20"))

    def test_discount_reservation_expiry_and_paid_consumption(self):
        self.store.create_campaign("NEWYEAR",20,days=30,limit=1)
        code="NEWYEAR"
        self.store.redeem_promo(10,"20",code,allow_discount=True)
        pid,percent=self.store.promo_discount(10,"20")
        self.assertEqual(percent,20)
        self.assertEqual(self.store.promo_discount(10,"21"),(None,0))
        self.store.redeem_promo(11,"21",code,allow_discount=True)
        second=self.store.promo_discount(11,"21")[0]
        with self.assertRaises(PromoError):
            self.store.create(10,"20",39,promo_id=pid,base_price=50)
        oid = self.store.create(10,"20",40,promo_id=pid,base_price=50)
        self.assertEqual(self.store.get(oid)["promo_id"],pid)
        self.assertEqual(self.store.promo_discount(10,"20"),(None,0))
        with self.assertRaises(PromoError):
            self.store.create(11,"21",40,promo_id=second,base_price=50)
        self.now += 901
        self.store.prune()
        self.assertEqual(self.store.promo_discount(10,"20"),(pid,20))
        self.assertEqual(self.store.promo_discount(11,"21"),(second,20))
        oid = self.store.create(10,"20",40,promo_id=pid,base_price=50)
        self.assertTrue(self.store.authorize(oid,10,"20","XTR",40,"query"))
        self.assertEqual(self.store.record(oid,10,"XTR",40,"charge"),"paid")
        self.now += 901
        self.store.record_refund(oid,10,"XTR",40,"charge")
        self.assertEqual(self.store.promo_discount(10,"20"),(None,0))

    def test_revoked_expired_and_kk_do_not_activate(self):
        pid,code = self.store.generate_promo("free-ms",days=1)
        self.store.revoke_promo(pid)
        with self.assertRaises(PromoError):
            self.store.redeem_promo(10,"20",code)
        _,expired = self.store.generate_promo("free-ms",days=1)
        _,kk = self.store.generate_promo("free-kk")
        self.now += 86401
        for key in (expired,kk):
            with self.assertRaises(PromoError):
                self.store.redeem_promo(10,"20",key)

    def test_authorized_order_blocks_key(self):
        oid = self.store.create(10,"20",50)
        self.store.authorize(oid,10,"20","XTR",50,"query")
        _,code = self.store.generate_promo("free-ms")
        with self.assertRaises(PromoError):
            self.store.redeem_promo(10,"20",code)
        self.assertEqual(self.store.promo_kind(code),"free-ms")
        self.assertEqual(self.store.get(oid)["state"],"authorized")

    def test_unused_binding_deletion_and_old_database(self):
        with self.store.connect(write=True) as db:
            db.execute("DROP TABLE promo_codes")
        self.store = PassOrders(self.path,key=b"p"*32,clock=lambda:self.now)
        pid=self.store.create_campaign("SUMMER",40)
        code="SUMMER"
        self.store.redeem_promo(10,"20",code,allow_discount=True)
        self.store.delete_unused_promos(10)
        self.assertEqual(self.store.promo_discount(10,"20"),(None,0))
        self.assertEqual(self.store.promo_kind(code),"sale-ms")
        reopened=PassOrders(self.path,key=b"p"*32,clock=lambda:self.now)
        self.assertEqual(reopened.promo_summary()["campaigns"],1)

    def test_permanent_free_key(self):
        _,code=self.store.generate_promo("free-ms",days=0)
        self.now+=3650*86400
        self.store.prune_promos()
        self.assertEqual(self.store.promo_kind(code),"free-ms")
        _,oid,_=self.store.redeem_promo(10,"20",code)
        self.assertIsNotNone(self.store.get(oid))
        with self.assertRaises(PromoError):
            self.store.redeem_promo(11,"21",code)

    def test_shared_campaign_multiple_buyers_and_revoke(self):
        cid=self.store.create_campaign("NEWYEAR",50,days=0,limit=0)
        for owner,subject in ((10,"20"),(11,"21")):
            self.store.redeem_promo(owner,subject,"NEWYEAR",allow_discount=True)
            pid,percent=self.store.promo_discount(owner,subject)
            self.assertEqual(percent,50)
            oid=self.store.create(owner,subject,25,promo_id=pid,base_price=50)
            self.assertTrue(self.store.authorize(oid,owner,subject,"XTR",25,"q"+str(owner)))
            self.assertEqual(self.store.record(oid,owner,"XTR",25,"c"+str(owner)),"paid")
            self.assertEqual(self.store.promo_discount(owner,subject),(None,0))
        campaigns,_=self.store.promo_list()
        self.assertEqual(campaigns[0]["paid"],2)
        self.store.revoke_promo(cid)
        with self.assertRaises(PromoError):
            self.store.redeem_promo(12,"22","NEWYEAR",allow_discount=True)

    def test_remove_unused_campaign_without_revoking_for_others(self):
        self.store.create_campaign("NEWYEAR",50)
        self.store.redeem_promo(10,"20","NEWYEAR",allow_discount=True)
        self.store.remove_discount(10,"20")
        self.assertEqual(self.store.promo_discount(10,"20"),(None,0))
        self.assertEqual(self.store.promo_kind("NEWYEAR"),"sale-ms")
        self.store.redeem_promo(11,"21","NEWYEAR",allow_discount=True)
        self.assertEqual(self.store.promo_name(11,"21"),"NEWYEAR")

    def test_best_discount_ties_favour_referral(self):
        refs = SimpleNamespace(attribution=lambda owner,subject:["1","2"])
        ui = PassPayments(self.store,None,None,None,None,"99","123","https://example.com/privacy",
                          "https://example.com/terms",enabled=True,price=100,referrals=refs,
                          discount=20,promo_enabled=True)
        self.store.create_campaign("SUMMER",35)
        self.store.redeem_promo(10,"20","SUMMER",allow_discount=True)
        pid=self.store.promo_discount(10,"20")[0]
        self.assertEqual(ui.quote_details(10,"20"),(65,None,pid,35))
        self.store.create_campaign("WINTER",20)
        self.store.redeem_promo(11,"21","WINTER",allow_discount=True)
        self.assertEqual(ui.quote_details(11,"21"),(80,["1","2"],None,20))


class UiTests(unittest.TestCase):
    def test_admin_and_promo_buttons(self):
        for admin in (True,False):
            _,markup=screen("home",is_admin=admin,admin_panel=True,orders_enabled=True,support_enabled=True)
            self.assertEqual("manage:home" in [b.callback_data for row in markup.inline_keyboard for b in row],admin)
        for enabled in (True,False):
            _,markup=screen("shop",promo_enabled=enabled)
            self.assertEqual("promo:home" in [b.callback_data for row in markup.inline_keyboard for b in row],enabled)
        text,markup=screen("pass",linked="20",live_price=65,base_price=100,discount_percent=35,promo_applied=True)
        self.assertIn("По промокоду:",text)
        self.assertIn("Купить · ⭐️ 65 (−35%)",[b.text for row in markup.inline_keyboard for b in row])

    def test_oauth_page_keeps_no_script_and_no_frame(self):
        response=page("<unsafe>",status=400)
        self.assertIn("<style>",response.text)
        self.assertIn("&lt;unsafe&gt;",response.text)
        self.assertNotIn("<script",response.text)
        self.assertNotIn('http-equiv="refresh"',response.text)
        self.assertIn("frame-ancestors 'none'",response.headers["Content-Security-Policy"])
        self.assertIn("style-src 'unsafe-inline'",response.headers["Content-Security-Policy"])


if __name__=="__main__":
    unittest.main()
