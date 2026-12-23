const { chromium } = require("playwright-core");
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const fs = require("node:fs");

const base = "http://127.0.0.1:3128";
const paths = ["/privacy-policy","/terms-of-service","/cookie-policy","/data-processing","/security"];
(async () => {
  let browser, server;
  try {
    assert(!await fetch(base).catch(()=>null), "Test port occupied");
    server = spawn(process.execPath,[require.resolve("next/dist/bin/next"),"start","-H","127.0.0.1","-p","3128"],
      {stdio:"ignore",windowsHide:true});
    for (let i=0; i<100; i++) {
      if ((await fetch(base).catch(()=>null))?.ok) break;
      await new Promise(resolve=>setTimeout(resolve,120));
    }
    browser = await chromium.launch({headless:true});
    const page = await browser.newPage();
    const errors = [];
    page.on("pageerror",e=>errors.push(e.message));
    await page.route("**/*",route=>route.request().url().startsWith(base) ? route.continue() : route.abort());
    fs.mkdirSync("test-results/policies",{recursive:true});
    for (const path of ["/","/products/jaxfor-finance","/login","/signup",...paths]) {
      const response = await page.goto(base+path);
      assert.equal(response.status(),200);
      assert.equal(page.url(),base+path);
      for (const href of paths) assert(await page.locator('nav a[href="'+href+'"]').first().isVisible(), path+href);
      if (!paths.includes(path)) continue;
      assert.equal(await page.locator("h1").count(),1);
      const content=await page.locator("main").innerText();
      assert(content.includes("Version 1 · Jaxfor Finance"));
      assert(!content.includes("[Legal Company Name]"));
      assert(await page.evaluate(()=>Array.from(document.querySelectorAll('a[href^="#"]')).every(a=>document.getElementById(a.hash.slice(1)))));
      for (const width of [320,390,768,1366]) {
        await page.setViewportSize({width,height:850});
        assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),path+" overflow at "+width);
        if(path==="/privacy-policy" && [390,1366].includes(width))
          await page.screenshot({path:"test-results/policies/privacy-"+width+".png"});
      }
      // Review PDFs sit together outside the web app. Keep links within the set.
      await page.evaluate(()=>{
        for (const a of document.querySelectorAll('article a[href^="/"]')) {
          const sibling=a.pathname.slice(1)+".pdf";
          a.replaceWith(document.createTextNode(a.textContent+" (see "+sibling+")"));
        }
      });
      await page.pdf({path:"test-results/policies"+path+".pdf",format:"A4",margin:{top:"16mm",bottom:"16mm",left:"16mm",right:"16mm"}});
    }
    assert((await fetch(base+"/dashboard",{redirect:"manual"})).headers.get("location").includes("/login"));
    assert.deepEqual(errors,[]);
    console.log("Signed-out access, footer links, mobile layouts, print and protected dashboard passed.");
  } finally {
    await browser?.close();
    server?.kill();
  }
})().catch(e=>{console.error(e);process.exitCode=1});
