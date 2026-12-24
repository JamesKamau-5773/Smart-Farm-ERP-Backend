# Capabilities

Generated from `app/services/access_policy.py` by `flask capabilities docs`. Do not edit by hand:
change the registry and run the command (a test fails while this file is out of date).

`GET /api/auth/me` returns `capabilities`: the names below that the signed-in user may perform
now. The same registry decides at the routes, so a capability listed is an action the server
accepts (record-level rules still apply: for example only an expense can be corrected). Show or
hide buttons by capability, not by role.

How an action is decided:

- **Page**: the user's page access must include it (the platform admin has no farm pages).
  "Own gate" means the action replaces the page its route's path falls under (for example heats
  due under `/api/v1/breeding/`): the roles and grant below decide, not that page.
- **Roles**: one of these roles, a role that inherits it (FARM_MANAGER includes FARM_HAND, FARM_SUPERVISOR; FARM_SUPERVISOR includes FARM_HAND), or a farm
  administrator (ADMIN, FARMER, FARM_ADMIN); or any role the farm owner has explicitly granted the **Grant**
  page. "Exactly" means only the listed roles count (no inheritance, farm administrators or
  grants).
- **Condition**: a farm-level fact that must also hold.
- **Writes**: farm-wide read-only rules apply (the public demo, and a farm whose subscription is READ_ONLY
  or NOT_STARTED: write actions are absent from `capabilities` then).

| Action | What | Roles | Page | Grant | Condition | Writes |
|---|---|---|---|---|---|---|
| `breeding.heat_observation.create` | Record a heat observation for a cow still in the herd (rolls its predicted heat window forward). | FARMER, FARM_HAND, VETERINARY_DOCTOR | — (own gate) | breeding | — | yes |
| `breeding.heats_due.view` | See the cows whose predicted heat window is open or opens soon (heat alerts), read-only. | FARMER, FARM_HAND, VETERINARY_DOCTOR | — (own gate) | breeding | — | no |
| `customers.archive` | Archive a buyer (hidden from lists and new deliveries; history and balance kept), or restore one. | FARMER | customers | customers | — | yes |
| `customers.balance.adjust` | Correct a buyer's balance, or enter an opening one, with a ledger entry that says why (and preview it). | FARMER | customers | customers | — | yes |
| `farm.settings.update` | Change the farm's settings (the milking sessions it milks). | exactly ADMIN, FARMER, FARM_ADMIN | — | — | a FARMER only on a single-farm workspace | yes |
| `finance.receipt.view` | See, preview and download customer receipts. | FARMER, FARM_HAND | finance | finance | — | no |
| `herd.animal.archive` | Archive an animal. | FARMER | herd | herd | — | yes |
| `herd.animal.dry_off` | Confirm that a cow is dried, or that she is still milked. The same people as changing her milking status. | FARMER | herd | herd | — | yes |
| `herd.calving.undo` | Undo a calving recorded by mistake (which archives its calves). | any role meeting the condition | herd | — | the farm owner (FARMER), or a person the owner gave it to (`can_undo_calvings`) | yes |
| `inventory.item.archive` | Archive an inventory item. | FARMER | inventory | inventory | — | yes |
| `inventory.item.data_fix` | Apply the suggested fix to an inventory item's data warning. | FARMER | inventory | inventory | — | yes |
| `inventory.item.restore` | Restore an archived inventory item. | FARMER | inventory | inventory | — | yes |
| `inventory.movement.record` | Record a stock movement: stock received, issued, or a stock count adjustment. | FARMER, FARM_HAND | inventory | inventory | — | yes |
| `ledger.correct` | Void a ledger entry and post its replacement. | FARMER | finance | finance | — | yes |
| `ledger.receipt_photo.add` | Attach a receipt photo to a ledger entry. | FARMER, FARM_HAND | finance | finance | — | yes |
| `member_dashboard.view` | Open the member dashboard (links to the member's own pages). | any role meeting the condition | — | — | any farm member with at least one page (not CUSTOMER by default, never the platform admin) | no |
| `members.invite` | Invite members to this workspace, one at a time or from a CSV. | exactly ADMIN, FARMER, FARM_ADMIN | member_admin | — | a FARMER only on a single-farm workspace | yes |
| `milk.hold.record` | Put a cow's milk on hold. | FARMER, FARM_HAND, VETERINARY_DOCTOR | safety | safety | — | yes |
| `milk.release` | Lock or release a cow's milk for sale (the safety hard lock). | exactly ADMIN, FARMER, FARM_ADMIN, VETERINARY_DOCTOR | medical | — | — | yes |
| `milk.test.record` | Record a milk test (a FAIL puts the milk on hold). | FARMER, FARM_HAND, VETERINARY_DOCTOR | safety | safety | — | yes |
| `notifications.view` | See the farm's notifications (breeding reminders, heat alerts, drying reminders), mark them read and get them by email. Each person sees only the kinds they can act on. | any role meeting the condition | — (own gate) | — | anyone who may see at least one kind: drying reminders for those who can confirm drying (`herd.animal.dry_off`), the others for FARMER and whoever has the breeding page | no |
| `production.yield.verify` | Mark a milk record as verified. | exactly ADMIN, FARMER, FARM_ADMIN, FARM_MANAGER | production | — | — | yes |
| `reports.financial` | View and download buyer statements and the farm performance report. | FARMER | reports | finance | — | no |
| `staff.calving_undo.grant` | Give or remove the permission to undo a calving. | exactly FARMER | staff | — | — | yes |
| `staff.onboard` | Invite or set up a login for a staff member's employee record. | FARMER | member_admin | member_admin | — | yes |
| `staff.password_reset` | Issue a one-time password reset link for a lower-ranked user. | any role meeting the condition | — | — | member-administration rank 70 or more (FARM_ADMIN, ADMIN, a single-farm FARMER, or the platform admin after two-factor authentication) | yes |
| `subscription.pay` | Pay for the farm's subscription. | exactly ADMIN, FARMER, FARM_ADMIN | — | — | a FARMER only on a single-farm workspace; only once subscriptions have started and the farm's trial has started (not NOT_STARTED), never in the demo or for the platform admin | no |
| `tasks.complete` | Mark a daily routine task as done (as the herdsman doing it). | exactly FARMER, FARM_HAND | tasks | — | — | yes |
| `units.list` | List the farm's unit helpers (e.g. a bucket in kg). | FARMER, FARM_HAND, VETERINARY_DOCTOR | feeding | feeding | — | no |
| `units.save` | Save a unit helper. | FARMER | feeding | feed | — | yes |
