import { chromium } from 'playwright';

const url = process.argv[2] || 'https://10.8.15.21/papers/sha256_0e51ba90ef390025d27aab680d799d3a04b890a0ada27888fc6a0b61ce85d58b.html';

(async () => {
  const browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({ ignoreHTTPSErrors: true });
  const page = await context.newPage();

  const errors = [];
  page.on('console', msg => {
    if (msg.type() === 'error') {
      errors.push({ type: msg.type(), text: msg.text(), location: msg.location() });
    }
  });
  page.on('pageerror', err => {
    errors.push({ type: 'pageerror', text: err.message, stack: err.stack });
  });

  await page.goto(url, { waitUntil: 'networkidle', timeout: 60000 });
  await page.waitForTimeout(3000);

  const hasButton = await page.locator('#paper-reader-menu-btn').count();
  const hasToolbar = await page.locator('#paper-reader-toolbar').count();

  await page.screenshot({ path: '/home/huapad/paper-lib/playwright-screenshot.png', fullPage: false });

  console.log('URL:', url);
  console.log('Toolbar found:', hasToolbar);
  console.log('Menu button found:', hasButton);
  console.log('Console/page errors:');
  console.log(JSON.stringify(errors, null, 2));

  await browser.close();
})();
