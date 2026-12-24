# Jaxfor Tally PC setup

In Jaxfor, open the company's Tally tab and select **Connect this company**,
or open Settings → Tally PCs and select **Connect to Tally**.
Choose an existing PC, select the detected Tally company, then choose
**Verify and connect**. An existing PC can serve multiple companies without
another installation or pairing code. Offline PCs show instructions to open
the connector, and the detected company list refreshes automatically.

For a computer that has never been paired, select **Add a new PC**.
Name the PC and generate a one-time code. Download the Windows setup on the
computer running Tally, run it, and enter the code in the pairing window.
Keep Tally open with the desired company loaded. The web wizard checks the
connection and lists the detected companies. Select the matching Jaxfor company
and Tally company, then choose **Verify and connect**.

Each PC needs its own pairing. Users sharing company records must be members of
the same Jaxfor firm. Pairing creates a connector for that firm. A code expires
after ten minutes and can only be used once. Closing the wizard revokes an unused
code. If pairing was interrupted after the code was consumed, generate a new code
and remove the unused PC from Tally PCs.

If Tally is closed or unresponsive, open Tally and the company and wait for the
next automatic check. The Windows tray connector reconnects automatically and
starts with Windows unless the user disables startup in its tray menu.
Existing connectors continue to work. Install the new version to use pairing
and company discovery. Exit an older running connector before opening the new
one. The tray menu provides a connection-change option for an existing setup.

## Release

The Windows connector workflow builds both ClearbookConnector.exe and
JaxforTallySetup.exe and publishes them to the existing connector-latest release.
The installer uses a per-user Windows installation. A code-signing certificate
is not configured, so Windows may show an unknown-publisher warning. Sign the
executable and installer with the publisher's certificate before distributing
them broadly. Deploy the backend migration and frontend with the new release.
The pairing endpoint requires the same Redis service used for request throttling.

Test with two Windows PCs, a Tally test company, and an administrator and staff
account in the same firm. Verify code expiry and reuse, reconnect after restart,
company selection, and separate posting history on each PC.
