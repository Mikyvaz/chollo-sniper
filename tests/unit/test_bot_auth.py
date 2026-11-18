"""S0.4: el bot solo atiende a su propietario: comandos, botones persistentes, vistas y formularios."""
import tests.unit._harness  # noqa: F401
import asyncio
import inspect
import unittest
from unittest import mock

import discord

import bot

DANGEROUS = ("radares", "eliminar", "purgar_vistas", "limpiar_alertas", "editar", "deshacer")


def fake_interaction(user_id, custom_id=None, itype=discord.InteractionType.component):
    inter = mock.MagicMock()
    inter.user.id = user_id
    inter.type = itype
    inter.data = {"custom_id": custom_id} if custom_id else {}
    inter.response.is_done.return_value = False
    inter.response.send_message = mock.AsyncMock()
    inter.followup.send = mock.AsyncMock()
    return inter


def ui_classes():
    views, modals = [], []
    for obj in vars(bot).values():
        if not inspect.isclass(obj) or obj in (bot.OwnerOnlyView, bot.OwnerOnlyModal):
            continue
        if issubclass(obj, discord.ui.Modal):
            modals.append(obj)
        elif issubclass(obj, discord.ui.View):
            views.append(obj)
    return views, modals


class TestOwnerOnly(unittest.TestCase):
    def test_owner_ids_are_parsed_from_a_free_list(self):
        self.assertEqual(bot.parse_owner_ids("123456789012345678, 223456789012345678;x"),
                         frozenset({123456789012345678, 223456789012345678}))
        self.assertEqual(bot.parse_owner_ids(""), frozenset())

    def test_configured_owner_is_authorised_without_asking_discord(self):
        with mock.patch.object(bot, "OWNER_IDS", frozenset({42})), \
             mock.patch.object(bot.bot, "is_owner", mock.AsyncMock(side_effect=AssertionError("no debe llamarse"))):
            inter = fake_interaction(42)
            self.assertTrue(asyncio.run(bot.reject_unauthorized(inter)))
            inter.response.send_message.assert_not_called()

    def test_application_owner_is_authorised(self):
        with mock.patch.object(bot, "OWNER_IDS", frozenset()), \
             mock.patch.object(bot.bot, "is_owner", mock.AsyncMock(return_value=True)):
            self.assertTrue(asyncio.run(bot.reject_unauthorized(fake_interaction(7))))

    def test_other_users_get_an_ephemeral_refusal(self):
        with mock.patch.object(bot, "OWNER_IDS", frozenset({42})), \
             mock.patch.object(bot.bot, "is_owner", mock.AsyncMock(return_value=False)):
            inter = fake_interaction(99)
            self.assertFalse(asyncio.run(bot.reject_unauthorized(inter)))
            args, kwargs = inter.response.send_message.call_args
            self.assertTrue(kwargs.get("ephemeral"))
            self.assertIn("No autorizado", args[0])
            self.assertIn("99", args[0])

    def test_refusal_uses_followup_if_the_interaction_was_already_answered(self):
        with mock.patch.object(bot, "OWNER_IDS", frozenset()), \
             mock.patch.object(bot.bot, "is_owner", mock.AsyncMock(return_value=False)):
            inter = fake_interaction(99)
            inter.response.is_done.return_value = True
            self.assertFalse(asyncio.run(bot.reject_unauthorized(inter)))
            inter.followup.send.assert_awaited_once()

    def test_owner_lookup_failure_denies(self):
        with mock.patch.object(bot, "OWNER_IDS", frozenset()), \
             mock.patch.object(bot.bot, "is_owner", mock.AsyncMock(side_effect=RuntimeError("sin red"))):
            self.assertFalse(asyncio.run(bot.reject_unauthorized(fake_interaction(5))))

    def test_slash_commands_go_through_the_owner_check(self):
        self.assertIsInstance(bot.bot.tree, bot.OwnerOnlyTree)
        with mock.patch.object(bot, "reject_unauthorized", mock.AsyncMock(return_value=False)) as guard:
            inter = fake_interaction(99, itype=discord.InteractionType.application_command)
            self.assertFalse(asyncio.run(bot.bot.tree.interaction_check(inter)))
            guard.assert_awaited_once()

    def test_every_view_and_modal_inherits_the_owner_check(self):
        views, modals = ui_classes()
        self.assertGreaterEqual(len(views), 10)
        self.assertGreaterEqual(len(modals), 8)
        for cls in views:
            self.assertTrue(issubclass(cls, bot.OwnerOnlyView), cls.__name__)
        for cls in modals:
            self.assertTrue(issubclass(cls, bot.OwnerOnlyModal), cls.__name__)

    def test_views_with_their_own_check_still_reject_non_owners(self):
        views, modals = ui_classes()

        async def check_all():
            failures = []
            for cls in views + modals:
                stub = mock.MagicMock()
                stub.user_id = 99  # su propia comprobación (mismo usuario que abrió el panel) pasaría
                if await cls.interaction_check(stub, fake_interaction(99)):
                    failures.append(cls.__name__)
            return failures

        with mock.patch.object(bot, "OWNER_IDS", frozenset({42})), \
             mock.patch.object(bot.bot, "is_owner", mock.AsyncMock(return_value=False)):
            self.assertEqual(asyncio.run(check_all()), [])

    def test_persistent_deal_buttons_do_nothing_for_non_owners(self):
        with mock.patch.object(bot, "reject_unauthorized", mock.AsyncMock(return_value=False)), \
             mock.patch.object(bot, "_handle_deal_action", mock.AsyncMock()) as handler:
            asyncio.run(bot.on_interaction(fake_interaction(99, custom_id="deal:hide:abc")))
            handler.assert_not_called()

    def test_persistent_deal_buttons_work_for_the_owner(self):
        with mock.patch.object(bot, "reject_unauthorized", mock.AsyncMock(return_value=True)), \
             mock.patch.object(bot, "_handle_deal_action", mock.AsyncMock()) as handler:
            asyncio.run(bot.on_interaction(fake_interaction(42, custom_id="deal:hide:abc")))
            handler.assert_awaited_once()

    def test_other_component_interactions_are_left_to_their_views(self):
        # Las vistas ya comprueban al propietario: on_interaction no debe responder dos veces
        with mock.patch.object(bot, "reject_unauthorized", mock.AsyncMock(return_value=False)) as guard:
            asyncio.run(bot.on_interaction(fake_interaction(99, custom_id="radar_select")))
            guard.assert_not_called()

    def test_dangerous_commands_are_hidden_from_non_admins(self):
        for name in DANGEROUS:
            cmd = bot.bot.tree.get_command(name)
            self.assertIsNotNone(cmd, name)
            self.assertIsNotNone(cmd.default_permissions, name)
            self.assertTrue(cmd.default_permissions.administrator, name)


if __name__ == "__main__":
    unittest.main()
