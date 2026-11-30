import io
import re

from django.contrib.auth import authenticate, get_user_model
from django.core.management import call_command, CommandError
from django.test import Client, TestCase, override_settings

from workforce import models


@override_settings(DEMO_MODE=True)
class AccountSetupTests(TestCase):
    def setUp(self):
        self.assertTrue(hasattr(models, 'AccountSetup'), '尚未提供一次性的自主账号设置流程')
        self.demo = get_user_model().objects.create_user('hrbp', password='previous-demo-password', first_name='HRBP 演示')
        self.org = models.Organization.objects.create(code='EC', name='电商')
        models.Access.objects.create(user=self.demo, organization=self.org, salary=True)

    def prepare(self):
        output = io.StringIO()
        call_command('prepare_account_setup', stdout=output)
        return re.search(r'(http://\S+/setup/[a-zA-Z0-9_-]+/)', output.getvalue()).group(1)

    def test_user_chooses_credentials_old_credentials_stop_working_and_data_stays(self):
        self.client.force_login(self.demo)
        url = self.prepare()
        self.assertIsNone(authenticate(username='hrbp', password='previous-demo-password'))
        self.assertEqual(self.client.get('/').status_code, 302)
        self.assertEqual(self.client.get(url).status_code, 200)
        response = self.client.post(url, {'username': '中文管理员', 'password1': 'Owner-Test-Password-928!',
                                          'password2': 'Owner-Test-Password-928!'})
        self.assertEqual(response.status_code, 302)
        owner = authenticate(username='中文管理员', password='Owner-Test-Password-928!')
        self.assertIsNotNone(owner)
        self.assertTrue(owner.is_staff and owner.is_superuser)
        self.assertEqual(self.client.get('/').status_code, 200)
        self.assertTrue(models.Organization.objects.filter(pk=self.org.pk).exists())
        self.assertTrue(models.Access.objects.filter(user=self.demo).exists())
        self.assertEqual(self.client.post(url, {'username': 'second-owner', 'password1': 'Owner-Test-Password-928!',
                                               'password2': 'Owner-Test-Password-928!'}).status_code, 404)
        self.assertFalse(get_user_model().objects.filter(username='second-owner').exists())

    def test_unknown_token_and_weak_or_mismatched_password_are_rejected(self):
        url = self.prepare()
        self.assertEqual(self.client.get('/setup/unknown-token/').status_code, 404)
        for password, confirm in [('123', '123'), ('Owner-Test-Password-928!', 'Different-Password-928!')]:
            response = self.client.post(url, {'username': 'chosen-owner', 'password1': password, 'password2': confirm})
            self.assertEqual(response.status_code, 200)
            self.assertFalse(get_user_model().objects.filter(username='chosen-owner').exists())
        self.assertFalse(models.AccountSetup.objects.get().completed)

    def test_preparation_cannot_replace_existing_real_account_or_completed_setup(self):
        owner = get_user_model().objects.create_user('existing-owner', password='owner-long-password')
        with self.assertRaises(CommandError):
            self.prepare()
        self.demo.refresh_from_db()
        self.assertTrue(self.demo.is_active)
        self.assertTrue(owner.is_active)

    def test_fresh_install_supports_setup_and_rotated_link_invalidates_previous(self):
        self.demo.is_active = False
        self.demo.save()
        first = self.prepare()
        second = self.prepare()
        self.assertNotEqual(first, second)
        self.assertEqual(self.client.get(first).status_code, 404)
        self.assertEqual(self.client.get(second).status_code, 200)

    def test_browser_form_policy_preserves_origin_and_valid_csrf_submission_succeeds(self):
        url = self.prepare()
        browser = Client(enforce_csrf_checks=True)
        page = browser.get(url)
        # 浏览器原生表单在 no-referrer 策略下提交 Origin:null，不能放行这种来源。
        origin = 'null' if page.headers.get('Referrer-Policy') == 'no-referrer' else 'http://127.0.0.1:8088'
        csrf = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page.content.decode()).group(1)
        response = browser.post(url, {'csrfmiddlewaretoken': csrf, 'username': 'chosen-owner',
                                     'password1': 'Owner-Test-Password-928!', 'password2': 'Owner-Test-Password-928!'},
                                HTTP_ORIGIN=origin, HTTP_HOST='127.0.0.1:8088')
        self.assertEqual(response.status_code, 302)
        self.assertNotContains(page, 'no-referrer')
        self.assertEqual(page.headers.get('Referrer-Policy'), 'strict-origin')
        self.assertIsNotNone(authenticate(username='chosen-owner', password='Owner-Test-Password-928!'))

    def test_csrf_rejects_opaque_external_and_missing_tokens_without_creating_user(self):
        url = self.prepare()
        browser = Client(enforce_csrf_checks=True)
        page = browser.get(url)
        csrf = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page.content.decode()).group(1)
        for origin, token in [('null', csrf), ('https://untrusted.example', csrf), ('http://127.0.0.1:8088', '')]:
            response = browser.post(url, {'csrfmiddlewaretoken': token, 'username': 'chosen-owner',
                                        'password1': 'Owner-Test-Password-928!', 'password2': 'Owner-Test-Password-928!'},
                                    HTTP_ORIGIN=origin, HTTP_HOST='127.0.0.1:8088')
            self.assertEqual(response.status_code, 403)
            self.assertContains(response, '重新打开页面', status_code=403)
        self.assertFalse(get_user_model().objects.filter(username='chosen-owner').exists())
        self.assertFalse(models.AccountSetup.objects.get().completed)
