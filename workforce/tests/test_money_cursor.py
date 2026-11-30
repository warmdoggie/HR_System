from django.test import SimpleTestCase


class MoneyCursorAssetsTests(SimpleTestCase):
    def test_login_page_loads_the_money_effect(self):
        response = self.client.get('/login/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'money-cursor.', count=2)
        self.assertContains(response, 'data-coin=')
        self.assertContains(response, 'data-note=')
