// Run after npm run build. All API responses are local fixtures.
const { chromium } = require("playwright-core");
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { setTimeout: pause } = require("node:timers/promises");

async function test() {
  const origin = "http://127.0.0.1:3117";
  const server = spawn(process.execPath, [require.resolve("next/dist/bin/next"), "start",
    "--hostname", "127.0.0.1", "--port", "3117"], { windowsHide: true, stdio: "ignore" });
  let browser;
  try {
    for (let i = 0; i < 100; i++) {
      assert.equal(server.exitCode, null, "Could not start test server");
      if (await fetch(origin).then(r => r.ok, () => false)) break;
      await pause(100);
    }
    browser = await chromium.launch({ headless: true });
    const context = await browser.newContext();
    await context.addCookies([{ name: "clearbook_token", value: "test", url: origin }]);
    await context.addInitScript(() => {
      localStorage.setItem("clearbook_token", "test");
      localStorage.setItem("clearbook_user", JSON.stringify({ user_id: "test", email: "ca@example.test", role: "ca_admin", full_name: "Test CA" }));
    });
    const client = { id: "sample", name: "Example", tally_company: "Example", status: "active" };
    const party = { name: "Shop", kind: "customer", credit_days: 30, maintain_billwise: true };
    const previews = [], approvals = []; let keys = 0;
    await context.route("**/*", route => {
      const req = route.request(), url = new URL(req.url()), path = url.pathname;
      if (!path.startsWith("/api/v1/")) return url.origin === origin ? route.continue() : route.abort();
      const headers = { "access-control-allow-origin": "*", "access-control-allow-headers": "*",
        "access-control-allow-methods": "GET,POST,OPTIONS" };
      if (req.method() === "OPTIONS") return route.fulfill({ status: 204, headers });
      let json = [];
      if (path.endsWith("/tally-queue")) json = { count: 0, clients: [], stale: false };
      if (path.endsWith("/clients/sample")) json = client;
      if (path.endsWith("/tally-setup")) json = { configured: true, setup: { checked_at: new Date().toISOString() } };
      if (path.endsWith("/automation")) json = { master_discovery: { state: "done", updated: "1" } };
      if (path.endsWith("/accounting-policy")) json = {
        company_guid:"guid",revision:0,evidence_version:"a".repeat(64),effective_policy:{inventory_tracking:true},
        fields:{currency:{review_required:true},tax_registered:{review_required:true},vat_rate:{review_required:true},inventory_tracking:{review_required:false}},
        unresolved:["currency","tax_registered","vat_rate"],candidates:{vat_rate:12.5,tax_registered:true,currency:"EUR"},sources:{inventory_tracking:"verified_tally"},
        rate_evidence:{documents_checked:2,currencies:{EUR:2},rates:{"12.5":2},issuer_rates:{"12.5":2},
          sources:[{document_id:"doc",file_name:"invoice-reference.pdf",role:"issuer",methods:["table"]}]}
      };
      if (path.endsWith("/generate-masters")) json = {
        client_id:"sample",
        company: "Example", generation_key: "original", documents: 1, warnings: ["Bank pending"],
        warehouses:[{source:"East Depot",files:["Invoice"],target:"",can_create:true,conflict:false}],
        godowns:["West Depot"], stock_groups:["Packaging"],
        exceptions:[{kind:"source",message:"Bank pending"},
          {kind:"warehouses",index:0,message:"Review East Depot"}],
        parties: [{ data: party, selected: true, missing: [], sources: ["Invoice"], confidence: 95 }],
        items: [{ name: "Mailer", unit: "Pack", parent_group: "Packaging", selected: true, confidence: 90,
          warehouses: [{name:"East Depot",verified:true}], batches:[{name:"LOT-46",verified:false}] },
          ...["Tape","Label"].map(name=>({name,unit:"Pack",parent_group:"Primary",selected:false,confidence:65,reason:"Confirm stock group"})),
          {name:"Unclear",unit:"Pack",parent_group:"Primary",selected:false,confidence:40,reason:"Confirm stock group"}],
        ledgers: [{ name: "Cash", selected: true, group: "Cash-in-Hand", action: "Verify" },
          {name:"Petty Cash", selected:false, group:"Cash-in-Hand", action:"Create",
           source_count:2, evidence_score:95, review_reasons:["Check the printed cash ledger"]},
          {name:"North Bank", selected:true, group:"Bank Accounts", action:"Create", purpose:"Required by documents",
           prefilled:{reason:"The only bank account named in the documents.",files:["bank.pdf"]}}]
      };
      if (path.endsWith("/generated-import")) {
        const body = req.postDataJSON();
        if (body.review_key) {
          approvals.push(body);
          json = { state: "queued" };
        } else {
          previews.push(body);
          json = { impact:{scope:"direct",files:["sale.pdf","delivery.pdf"]}, review_key: "preview-" + (++keys), masters: { company: "Example", groups: [],
            units: [], warehouses:body.warehouses, rows: body.parties, items: body.items, existing_items: [], existing_parties: [] } };
        }
      }
      return route.fulfill({ headers, json });
    });
    const page = await context.newPage();
    page.setDefaultTimeout(10000);
    page.on("pageerror", e => console.error(e.stack));
    await page.goto(origin + "/clients/sample?tab=tally");
    const approve = page.getByRole("button", { name: "Approve and verify selected masters" });
    await approve.waitFor();
    // An unconfirmed policy is open and comes before every other setup section.
    await page.getByText("Company accounting policy · Confirm this first").waitFor();
    assert.equal(await page.getByText("Filled in from your documents. Check and confirm once.").isVisible(),true);
    await page.getByText("Filled in from your documents. Check and confirm once.").waitFor();
    assert.equal(await page.getByLabel("Currency code").inputValue(),"EUR");
    assert.equal(await page.getByLabel(/Registered for VAT/).inputValue(),"yes");
    assert.equal(await page.getByLabel(/Applicable standard tax rate/).inputValue(),"12.5");
    assert.equal(await page.getByLabel(/Track inventory/).isVisible(),false);
    await page.getByRole("button",{name:"Show all policy fields"}).click();
    assert.equal(await page.getByLabel(/Track inventory/).inputValue(),"yes");
    assert.equal(await page.getByLabel(/I have verified these company settings/).isChecked(),false);
    await page.getByText("Sources and exclusions").click();
    await page.getByText(/invoice-reference\.pdf/).waitFor();
    await page.getByText("2 documents in direct review scope").click();
    await page.getByText("delivery.pdf",{exact:true}).waitFor();
    // The empty-group question is asked once for every item it covers, and never for a grouped item.
    const goods=page.getByRole("region",{name:"Stock group"});
    await goods.getByRole("heading",{name:"What kind of goods are these 2 items?"}).waitFor();
    assert.equal(previews.at(-1).items.length,1,"Nothing is grouped before the answer");
    assert.equal(await goods.getByRole("button",{name:/Use this group/}).isDisabled(),true);
    await goods.getByLabel(/Stock group for all/).fill("packaging");
    await goods.getByRole("button",{name:"Use this group for all 2"}).click();
    assert.equal(await goods.count(),0);
    await approve.waitFor();
    assert.deepEqual(previews.at(-1).items.map(i=>[i.name,i.parent_group]),[["Mailer","Packaging"],["Tape","Packaging"],["Label","Packaging"]]);
    for(const name of [/^Tape/,/^Label/])await page.getByRole("checkbox",{name}).uncheck();
    await approve.waitFor();previews.splice(1);
    assert.deepEqual(previews[0].parties, [party]);
    assert.equal(previews[0].items.length, 1);
    assert.match(previews[0].ledger_csv, /Cash-in-Hand/);
    assert.doesNotMatch(previews[0].ledger_csv, /Petty Cash/);
    assert.match(previews[0].ledger_csv, /North Bank/);
    await page.getByText(/Filled in for you\. The only bank account named/).waitFor({state:"attached"});
    assert.equal(previews[0].warehouses, undefined);
    await page.getByText("Check 2 exceptions", {exact:true}).waitFor();
    await page.getByText("Existing Tally group").first().waitFor({state:"attached"});
    await page.getByLabel("Match warehouse East Depot").selectOption("create");
    await page.getByText("Check 1 exception", {exact:true}).waitFor();
    await page.getByText("Create warehouse under Primary · East Depot").waitFor();
    assert.equal(await page.getByRole("note").count(),0);
    assert.deepEqual(previews[1].warehouses,[{source:"East Depot",target:"East Depot",create:true}]);
    for (const label of ["2 supporting documents", "Check the printed cash ledger", "East Depot", "LOT-46"])
      await page.getByText(label, {exact:false}).first().waitFor({state:"attached"});
    await page.getByRole("checkbox", { name: /Mailer/ }).uncheck();
    assert.equal(await approve.count(), 0);
    await approve.waitFor();
    assert.equal(approvals.length, 0);
    await Promise.all([page.waitForResponse("**/tally-setup/generated-import"), approve.click()]);
    assert.deepEqual(approvals, [{ ...previews[2], review_key: approvals[0].review_key }]);
    assert.deepEqual(approvals[0].items, []);
    console.log("Automatic selection, preview invalidation and explicit approval passed");
  } finally {
    server.kill();
    await browser?.close();
  }
}

test().catch(e => { console.error(e); process.exitCode = 1; });
