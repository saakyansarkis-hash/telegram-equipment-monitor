import unittest
from unittest.mock import AsyncMock, patch
from ads_broadcast import Ads, AdsError


def owner(text=None, **extra):
    return {"chat":{"id":123,"type":"private"},"from":{"id":123},"text":text,**extra}


def group(command, sender_id=321):
    return {"chat":{"id":-1001,"type":"supergroup","title":"Test group"},"from":{"id":sender_id},"text":command+"@spec_clients_bot"}


class TestAds(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.ads=Ads("test-token",123,":memory:",lambda text: None)
        self.ads.say=AsyncMock()
        self.ads.api=AsyncMock()
        self.ads.api.side_effect=self.fake_api

    async def fake_api(self, method, **params):
        if method=="getMe":
            return {"username":"spec_clients_bot"}
        if method=="getChatMember":
            return {"status":"administrator" if params["user_id"]==321 else "member"}
        return {"message_id":1}

    async def asyncTearDown(self):
        if self.ads.task:
            await self.ads.task
        self.ads.db.close()

    async def test_only_group_admin_can_opt_in_and_out(self):
        await self.ads.group_command(group("/ads_allow",999))
        self.assertEqual(self.ads.groups(),[])
        await self.ads.group_command(group("/ads_allow"))
        self.assertEqual(self.ads.groups(),[("-1001","Test group")])
        await self.ads.group_command(group("/ads_stop",999))
        self.assertEqual(len(self.ads.groups()),1)
        await self.ads.group_command(group("/ads_stop"))
        self.assertEqual(self.ads.groups(),[])

    async def test_owner_only_and_confirmation(self):
        other=owner("/ads_new")
        other["from"]["id"]=999
        self.assertFalse(await self.ads.handle(other))
        self.assertIsNone(self.ads.draft)
        await self.ads.group_command(group("/ads_allow"))
        self.ads.api.reset_mock()
        await self.ads.handle(owner("/ads_new"))
        await self.ads.handle(owner("Продам крошку"))
        await self.ads.handle(owner("/ads_to 1"))
        await self.ads.handle(owner("/ads_send incorrect"))
        self.ads.api.assert_not_awaited()
        nonce=self.ads.draft["nonce"]
        await self.ads.handle(owner("/ads_send "+nonce))
        await self.ads.task
        self.ads.api.assert_awaited_once_with("sendMessage",chat_id="-1001",text="Продам крошку")
        await self.ads.handle(owner("/ads_send "+nonce))
        self.assertEqual(self.ads.api.await_count,1)

    async def test_revoked_consent_skips_and_limit_stops(self):
        await self.ads.group_command(group("/ads_allow"))
        self.ads.db.execute("INSERT INTO ad_groups VALUES(?,?,?,?)",("-1002","Other","321",1))
        self.ads.db.commit()
        self.ads.api.reset_mock()
        self.ads.api.side_effect=AdsError(429)
        await self.ads.send_campaign({"selected":[("-999","Revoked"),("-1001","Test group"),("-1002","Other")],"method":"sendMessage","payload":{"text":"Test"}})
        self.ads.api.assert_awaited_once_with("sendMessage",chat_id="-1001",text="Test")
        statuses=[r[0] for r in self.ads.db.execute("SELECT status FROM ad_history ORDER BY rowid")]
        self.assertEqual(statuses,["согласие отозвано","остановлено: лимит Telegram"])

if __name__=="__main__":
    unittest.main()
