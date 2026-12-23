"""Frontend-only checks for the rendered settings template."""

import json
from html.parser import HTMLParser
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape


class FieldParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.groups = {}
        self.inputs = {}
        self.options = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'div' and 'settings-field' in attrs.get('class', '').split():
            self.groups[attrs['data-field']] = attrs
        if tag == 'input' and 'id' in attrs:
            self.inputs[attrs['id']] = attrs
        if tag == 'option':
            self.options.append(attrs)


def test_rendered_baselines_are_safe_and_sensitive_values_are_not_rendered():
    template_dir = Path(__file__).resolve().parents[2] / 'WebGui' / 'templates'
    env = Environment(loader=FileSystemLoader(str(template_dir)), autoescape=select_autoescape(['html']))
    env.globals['get_flashed_messages'] = lambda **kwargs: []
    fields = [
        ('Mode', {'type': 'enum', 'name': 'Mode', 'options': ['Photo', 'Video']}),
        ('choice', {'type': 'enum', 'name': 'Choice', 'options': [['a"b', '<x>']]}),
        ('credentials', {'type': 'password', 'name': 'Credentials'}),
        ('api_token', {'type': 'text', 'name': 'Token'}),
    ]
    values = {'Mode': 'Photo', 'choice': ['a"b', '<x>'],
              'credentials': 'do-not-render-password', 'api_token': 'do-not-render-token'}
    rendered = env.get_template('settings_form.html').render(
        current_level='advanced', current_lang='en', hostname='camera', i18n={},
        grouped_schema={'Settings': fields}, current_values=values,
        language_options=[{'code': 'en', 'name': 'English'}, {'code': 'sv', 'name': 'Svenska'}],
        webgui_locale='en-GB',
    )
    parser = FieldParser()
    parser.feed(rendered)
    assert json.loads(parser.groups['Mode']['data-baseline']) == 'Photo'
    assert json.loads(parser.groups['choice']['data-baseline']) == ['a"b', '<x>']
    assert json.loads(parser.options[-1]['value']) == ['a"b', '<x>']
    for name in ('credentials', 'api_token'):
        assert parser.groups[name]['data-sensitive'] == 'true'
        assert 'data-baseline' not in parser.groups[name]
        assert parser.inputs[name]['value'] == ''
    assert 'do-not-render-password' not in rendered
    assert 'do-not-render-token' not in rendered
    assert 'mqttBrokerPassword' not in parser.inputs
    assert 'mqttBrokerPassword' not in parser.groups