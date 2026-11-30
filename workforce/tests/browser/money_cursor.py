"""Run with: python workforce/tests/browser/money_cursor.py (requires Playwright)."""
from pathlib import Path
import unittest

from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parents[3]
STATIC = ROOT / 'workforce' / 'static' / 'workforce'


class MoneyCursorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(channel='msedge', headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.page = self.browser.new_page(viewport={'width': 1100, 'height': 760})
        self.page.set_default_timeout(5000)
        self.errors = []
        self.page.on('pageerror', lambda error: self.errors.append(str(error)))

    def tearDown(self):
        self.assertEqual(self.errors, [])
        self.page.close()

    def load(self, reduced_motion='no-preference', touch=False):
        self.page.emulate_media(reduced_motion=reduced_motion)
        if touch:
            self.page.close()
            self.page = self.browser.new_page(is_mobile=True, has_touch=True)
        def asset(route):
            path = STATIC / route.request.url.rsplit('/', 1)[-1]
            if path.exists():
                route.fulfill(path=str(path))
            else:
                route.fulfill(status=404, body='')
        self.page.route('https://cursor.test/static/**', asset)
        self.page.route('https://cursor.test/', lambda route: route.fulfill(body='''
            <html><head><meta charset="utf-8"><link rel="stylesheet" href="/static/money-cursor.css"></head>
            <body style="min-height:1400px"><h1>鼠标动效交互检查</h1>
            <button style="position:absolute;left:400px;top:300px" onclick="this.textContent='已保存'">保存</button>
            <input aria-label="金额" style="position:absolute;left:400px;top:380px">
            <script defer src="/static/money-cursor.js" data-coin="/static/cursor-coin.svg" data-note="/static/cursor-note.svg"></script>
            </body></html>''', content_type='text/html'))
        self.page.goto('https://cursor.test/')

    def move(self):
        self.page.mouse.move(100, 150)
        self.page.mouse.move(650, 230, steps=16)
        self.page.wait_for_timeout(40)

    def test_movement_draws_trail_without_blocking_controls_and_then_cleans_up(self):
        self.load()
        self.move()
        sprites = self.page.locator('.money-cursor-sprite')
        self.assertGreater(sprites.count(), 0, 'Mouse movement must produce a visible money trail')
        self.assertLessEqual(sprites.count(), 12)
        self.assertTrue(sprites.evaluate_all('(els) => els.every(el => el.complete && el.naturalWidth > 0)'))
        self.page.get_by_role('button', name='保存').click()
        self.assertEqual(self.page.get_by_role('button', name='已保存').inner_text(), '已保存')
        self.page.get_by_role('textbox', name='金额').fill('345000')
        self.assertEqual(self.page.get_by_role('textbox').input_value(), '345000')
        self.page.wait_for_timeout(1300)
        self.assertEqual(sprites.count(), 0)
        self.assertEqual(self.page.evaluate('document.getAnimations().length'), 0)

    def test_click_pops_one_coin_and_input_click_does_not(self):
        self.load()
        self.page.mouse.click(250, 300)
        self.assertEqual(self.page.locator('.money-cursor-pop').count(), 1)
        self.page.wait_for_timeout(1100)
        self.page.get_by_role('textbox', name='金额').click()
        self.assertEqual(self.page.locator('.money-cursor-pop').count(), 0)

    def test_fast_movement_bounds_particle_count(self):
        self.load()
        self.page.mouse.move(30, 100)
        self.page.mouse.move(1000, 650, steps=60)
        self.assertGreater(self.page.locator('.money-cursor-sprite').count(), 0)
        self.assertLessEqual(self.page.locator('.money-cursor-sprite').count(), 12)

    def test_reduced_motion_disables_particles_including_after_preference_change(self):
        self.load()
        self.move()
        self.assertGreater(self.page.locator('.money-cursor-sprite').count(), 0)
        self.page.emulate_media(reduced_motion='reduce')
        self.page.wait_for_timeout(40)
        self.move()
        self.page.mouse.click(250, 300)
        self.assertEqual(self.page.locator('.money-cursor-sprite').count(), 0)

    def test_touch_has_no_trail(self):
        self.load(touch=True)
        self.page.touchscreen.tap(250, 300)
        self.assertEqual(self.page.locator('.money-cursor-sprite').count(), 0)

    def test_user_can_enable_effects_with_reduced_motion_and_turn_them_off(self):
        self.load(reduced_motion='reduce')
        self.move()
        self.assertEqual(self.page.locator('.money-cursor-sprite').count(), 0)
        self.assertEqual(self.page.get_by_role('button', name='开启鼠标动效').count(), 1)
        self.page.get_by_role('button', name='开启鼠标动效').click()
        self.page.reload()
        self.move()
        self.assertGreater(self.page.locator('.money-cursor-sprite').count(), 0)
        self.page.get_by_role('button', name='关闭鼠标动效').click()
        self.move()
        self.page.mouse.click(250, 300)
        self.assertEqual(self.page.locator('.money-cursor-sprite').count(), 0)


if __name__ == '__main__':
    unittest.main(verbosity=2)
