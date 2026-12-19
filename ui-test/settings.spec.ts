import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { expect, test } from '@playwright/test';

// Render the packaged settings assets with Homebridge's browser API mocked.
// The Node and Python tests exercise real IPC, session and worker boundaries.
const mock = `
let prepared=false, authorized=false, job={phase:'idle'}, code='setup_needed', selected=false, saves=0;
let config=[{platform:'ZephyrConnect', name:'Range hood', enabled:false, allowControl:false, _bridge:{username:'02:00:00:00:00:01',port:51234}}];
const reading=()=>({schema_version:1, model:'Demo hood',observed_at:new Date().toISOString(),cloud_online:true,mqtt_connected:false,
  capabilities:{max_fan_speed:6,max_light_level:3,max_grease_filter_hours:60,max_charcoal_filter_hours:null},
  state:{fan_speed:2,light_level:1,grease_life_pct:82,power_on:true,delay_remaining_s:0,delay_set_s:0,grease_used_min:650,charcoal_used_min:null,charcoal_life_pct:null,recirculating:false}});
window.fixture={get config(){return config},get saves(){return saves},expire(){code='authorization_expired';}};
window.homebridge={getPluginConfig:async()=>structuredClone(config),updatePluginConfig:async x=>{config=structuredClone(x);return x},savePluginConfig:async()=>{saves++},fixScrollHeight:()=>{},
  request:async (path,body)=>{
    if(path==='/status')return {ok:true,prepared,authorized,code,job,revision:authorized?'a'.repeat(32):null,reachable:code==='ready',reading:code==='ready'?reading():null,uncertain:false};
    if(path==='/prepare'){prepared=true;code='no_account';job={phase:'prepared'};}
    if(path==='/authorize'){
      if(body.email.endsWith('store.invalid'))job={phase:'error',code:'account_not_found'};
      else if(body.password==='fixture-wrong')job={phase:'error',code:'wrong_credentials'};
      else if(body.password==='fixture-empty')job={phase:'error',code:'no_hood'};
      else {job={phase:'choose',flow:'fixture-flow',choices:[{id:0,model:'Demo hood',mac_suffix:'00:00:42'},{id:1,model:'Demo hood 2',mac_suffix:'00:00:43'}]};}
    }
    if(path==='/confirm'){if(body.flow!=='fixture-flow'||body.confirm!==true)return {ok:false,code:'invalid_request'};selected=true;authorized=true;code='ready';job={phase:'authorized'};}
    if(path==='/cancel'){job={phase:'idle'};}
    if(path==='/sign-out'){if(!body.confirm)return {ok:false,code:'invalid_request'};authorized=false;selected=false;code='no_account';job={phase:'signed_out'};}
    return {ok:true,job};
  }};
`;

for (const [width, height, theme] of [
  [390, 844, 'light'],
  [900, 880, 'light'],
  [375, 812, 'dark'],
] as const) {
  test(`Config UI sign-in and recovery ${width} ${theme}`, async ({ page }, info) => {
    const errors: string[] = [];
    page.on('pageerror', (error) => errors.push(error.message));
    page.on('console', (message) => {
      if (message.type() === 'error') errors.push(message.text());
    });
    await page.setViewportSize({ width, height });
    await page.emulateMedia({ colorScheme: theme });
    await page.addInitScript({ content: mock });
    await page.route('https://zephyr-settings.invalid/**', async (route) => {
      const name = new URL(route.request().url()).pathname.slice(1) || 'index.html';
      if (!['index.html', 'style.css', 'ui.js', 'icon.png'].includes(name)) return route.abort();
      const body = await readFile(join('homebridge-ui', 'public', name));
      await route.fulfill({
        body,
        contentType: name.endsWith('.html')
          ? 'text/html; charset=utf-8'
          : name.endsWith('.css')
            ? 'text/css; charset=utf-8'
            : name.endsWith('.js')
              ? 'text/javascript; charset=utf-8'
              : 'image/png',
      });
    });
    await page.goto('https://zephyr-settings.invalid/index.html');
    const screenshot = async (name: string) => {
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(
        true,
      );
      await page
        .locator('#zephyr-settings')
        .screenshot({ path: info.outputPath(name + '.png'), animations: 'disabled' });
    };
    await expect(page.getByRole('button', { name: 'Prepare connection' })).toBeVisible();
    await screenshot('prepare');
    await page.getByRole('button', { name: 'Prepare connection' }).click();
    await expect(page.getByRole('heading', { name: 'Sign in to Zephyr Connect' })).toBeVisible();
    await screenshot('sign-in');
    const login = async (email: string, password: string) => {
      await page.getByLabel('Connect account email').fill(email);
      await page.getByLabel('Connect password').fill(password);
      await page.getByRole('button', { name: 'Find my hood' }).click();
      await expect(page.getByLabel('Connect password')).toHaveValue('');
    };
    await login('fixture@store.invalid', 'fixture-only');
    await expect(page.getByRole('alert')).toContainText('Connect account not found');
    await login('fixture@example.invalid', 'fixture-wrong');
    await expect(page.getByRole('alert')).toContainText('Sign-in rejected');
    await screenshot('rejected');
    await login('fixture@example.invalid', 'fixture-empty');
    await expect(page.getByRole('alert')).toContainText('No hood found');
    await screenshot('no-hood');
    await login('fixture@example.invalid', 'fixture-only');
    await expect(page.getByRole('heading', { name: 'Confirm your hood' })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Connect this hood' })).toBeDisabled();
    await page.getByRole('button', { name: 'Cancel', exact: true }).click();
    await expect(page.getByRole('heading', { name: 'Sign in to Zephyr Connect' })).toBeVisible();
    await login('fixture@example.invalid', 'fixture-only');
    await page.getByRole('radio', { name: /Demo hood Wi-Fi address ends in 00:00:42/ }).check();
    await screenshot('choose');
    await page.getByRole('button', { name: 'Connect this hood' }).click();
    await expect(page.getByText('Latest hood reading')).toBeVisible();
    await expect(page.getByRole('switch', { name: /Allow manual controls/ })).not.toBeChecked();
    await expect(page.getByRole('switch', { name: /Show hood in Apple Home/ })).toBeChecked();
    await page.getByRole('button', { name: 'Save settings' }).click();
    await expect(page.locator('#save-feedback')).toContainText('Settings saved');
    await screenshot('connected');
    const saved = (await page.evaluate('JSON.stringify(window.fixture.config)')) as string;
    expect(saved).toContain('"enabled":true');
    expect(saved).toContain('"allowControl":false');
    expect(saved).toContain('"_bridge"');
    expect(saved).not.toMatch(/fixture-only|fixture@example.invalid|password|tokens/);
    await page.evaluate('window.fixture.expire()');
    await page.getByRole('button', { name: 'Refresh connection status' }).click();
    await expect(page.locator('#status-title')).toContainText('Reconnect your account');
    await expect(page.getByRole('heading', { name: 'Sign in to Zephyr Connect' })).toBeVisible();
    await page.getByRole('button', { name: 'Sign out', exact: true }).click();
    await page.getByRole('button', { name: 'Sign out of plugin' }).click();
    await expect(page.locator('#status-title')).toContainText('Connect your account');
    expect(errors).toEqual([]);
  });
}
