import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from account_ads import AccountAds

def owner(text=None, **extra):
    return {"chat":{"id":123,"type":"private"},"from":{"id":123},"text":text,**extra}

class AccountTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client=SimpleNamespace(get_me=AsyncMock(return_value=SimpleNamespace(id=123,bot=False)),
            get_messages=AsyncMock(return_value=SimpleNamespace(sender_id=55,raw_text="Реклама разрешена.")),
            get_permissions=AsyncMock(return_value=SimpleNamespace(is_admin=True)),
            send_message=AsyncMock(),send_file=AsyncMock())
        self.ads=AccountAds("test",123,":memory:",lambda x:None,self.client)
        self.ads.say=AsyncMock()
        self.entity=SimpleNamespace(username="test_group")
        self.ads.visible=AsyncMock(return_value={"-1001":("Test",self.entity)})

    async def asyncTearDown(self):
        if self.ads.task:
            await self.ads.task
        self.ads.db.close()

    async def test_admin_rule_and_confirmation(self):
        await self.ads.handle(owner("/account_allow https://t.me/test_group/25"))
        self.assertEqual(self.ads.approved_rows(),[])
        await self.ads.handle(owner("/account_approve wrong"))
        self.assertEqual(self.ads.approved_rows(),[])
        await self.ads.handle(owner("/account_approve "+self.ads.pending_rule[4]))
        self.assertEqual(len(self.ads.approved_rows()),1)
        self.client.send_message.assert_not_awaited()

    async def test_denial_and_non_admin(self):
        self.assertFalse(self.ads.allowed_rule("Реклама запрещена"))
        self.assertFalse(self.ads.allowed_rule("Реклама не разрешена"))
        self.client.get_permissions.return_value=SimpleNamespace(is_admin=False)
        await self.ads.request_rule("https://t.me/test_group/25")
        self.assertIsNone(self.ads.pending_rule)

    async def test_identity(self):
        self.client.get_me.return_value=SimpleNamespace(id=999,bot=False)
        self.assertFalse(await self.ads.identity_ok())

    async def test_send_only_confirmed_and_cooldown(self):
        await self.ads.request_rule("https://t.me/test_group/25")
        await self.ads.handle(owner("/account_approve "+self.ads.pending_rule[4]))
        await self.ads.handle(owner("/account_new"))
        await self.ads.handle(owner("Продам крошку"))
        await self.ads.handle(owner("/account_to 1"))
        await self.ads.handle(owner("/account_send wrong"))
        self.client.send_message.assert_not_awaited()
        code=self.ads.draft["nonce"]
        await self.ads.handle(owner("/account_send "+code))
        await self.ads.task
        self.client.send_message.assert_awaited_once()
        self.assertTrue(self.ads.recent("-1001"))
        await self.ads.handle(owner("/account_send "+code))
        self.assertEqual(self.client.send_message.await_count,1)

    async def test_rule_changed(self):
        await self.ads.request_rule("https://t.me/test_group/25")
        await self.ads.handle(owner("/account_approve "+self.ads.pending_rule[4]))
        rows=self.ads.approved_rows()
        self.client.get_messages.return_value=SimpleNamespace(sender_id=55,raw_text="Реклама запрещена")
        await self.ads.send_account({"kind":"text","text":"Продам","selected":rows})
        self.client.send_message.assert_not_awaited()
        self.assertEqual(self.ads.approved_rows(),[])


    async def test_second_account_pair_and_revoke(self):
        self.client.get_me.return_value=SimpleNamespace(id=999,bot=False)
        self.ads.api=AsyncMock()
        await self.ads.handle(owner("/account_pair"))
        code=self.ads.pending_pair[1]
        def other(uid, command):
            return {"chat":{"id":uid,"type":"private"},"from":{"id":uid},"text":command}
        await self.ads.link_command(other(888,"/account_link "+code))
        self.assertFalse(await self.ads.identity_ok())
        await self.ads.link_command(other(999,"/account_link wrong"))
        self.assertFalse(await self.ads.identity_ok())
        await self.ads.link_command(other(999,"/account_link "+code))
        self.assertTrue(await self.ads.identity_ok())
        self.assertIsNone(self.ads.pending_pair)
        self.assertFalse(await self.ads.handle(other(999,"/account_new")))
        await self.ads.revoke_command(other(888,"/account_revoke"))
        self.assertTrue(await self.ads.identity_ok())
        await self.ads.revoke_command(other(999,"/account_revoke"))
        self.assertFalse(await self.ads.identity_ok())
        self.client.send_message.assert_not_awaited()

    async def test_expired_pair(self):
        self.client.get_me.return_value=SimpleNamespace(id=999,bot=False)
        await self.ads.handle(owner("/account_pair"))
        uid,code,_=self.ads.pending_pair
        self.ads.pending_pair=(uid,code,time.time()-1)
        await self.ads.link_command({"chat":{"id":999,"type":"private"},"from":{"id":999},"text":"/account_link "+code})
        self.assertFalse(await self.ads.identity_ok())

# Include tender regression tests in existing production build test suite.
from test_tender_monitor import TenderTests, TenderDocumentTests, DirectEISTests
