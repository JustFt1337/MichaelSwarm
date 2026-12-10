# Access to Michael Swarm and the private Telegram chat

Game: https://www.roblox.com/games/104426432505747/Michael-Swarm
Chat: https://t.me/MichaelSwarm

## Existing access

The profile (including immediately after OAuth linking), shop and pass screen check current membership in ROBLOX_GROUP_ID using the official filtered Open Cloud group memberships endpoint. A positive response shows "Пропуск уже есть" and hides the purchase action. No fake Stars receipt is created for manually admitted or older members. A failed membership lookup is not treated as absence of membership. The live invoice and pre-checkout handlers independently check for existing membership and a pending join request; a failed check blocks payment. Group membership must actually grant access in the game's own Roblox configuration.

## Telegram chat

- Add the bot to the intended @MichaelSwarm chat as an administrator and allow it to invite users / approve join requests (can_invite_users). Ensure joining requires a request; other admins or direct invite links must not bypass that configuration if access is meant to be restricted.
- PRIVATE_CHAT_ENABLED=1 (default) registers chat_join_request in production, including STARS_MODE=off. Set it to 0 to disable the new join-request handler. The Telegram test environment never handles real chat requests.
- At startup the bot resolves @MichaelSwarm, checks the chat type and its own admin permission, and prints the resolved numeric ID in the log. Optionally pin it via PRIVATE_CHAT_ID=-100... to avoid relying on username resolution. If resolution or permission checks fail, no chat requests are approved; the rest of the bot still starts. Restart after fixing permissions. Verify the ID is that of your intended chat before pinning it. The URL buttons use the supplied t.me link.
- The handler only accepts requests for the exact resolved/pinned chat ID. It uses the Telegram account that actually submitted the request, its current verified Roblox link, and a fresh membership check in ROBLOX_GROUP_ID. A known refunded or disputed-refund order blocks automatic admission until reviewed. Unlinked users, non-members, and failed checks remain pending, not automatically declined. Existing group members count as having access even if there is no Stars order. A successful payment alone is insufficient if group admission has not happened yet.
- The bot does not archive chat content or create a separate join-request database. It processes the chat ID, applicant ID and membership status transiently. The bot does not automatically remove users already in the chat after unlinking, leaving Roblox or refunding; administrators must manage these cases manually. Telegram stores chat membership and requests independently.
- Old pending requests may need manual review or cancellation and re-submission after linking or after a temporary API failure. No bulk approval is performed.

## Test while sales are off

1. Confirm the chat ID and administrator/invite permission from the startup log.
2. Link a Roblox account that is already in the group. Profile and pass screen should show existing access and both links; no payment button.
3. From that same Telegram account, submit a fresh chat request. It should be approved.
4. From an unlinked Telegram account or a linked Roblox account outside the group, submit a request. It must remain pending.
5. Check that unrelated chats are ignored and the bot continues to run if its invite permission is removed.
6. Run python -m unittest discover -s tests -v. Verify old invoice rejection and successful fulfilment notifications in a controlled environment before enabling real Stars sales.

The feature does not switch on real sales. Update the public privacy and terms notices to describe membership checks and chat admission, and confirm any platform/age eligibility rules before deployment.
