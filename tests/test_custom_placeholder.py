import importlib.resources
import re

def test_custom_placeholder_contains_proxy():
    # Load the desktop module source as text
    desktop_path = importlib.resources.files('my_ai_agent.ui').joinpath('desktop.py')
    text = desktop_path.read_text(encoding='utf-8')
    assert re.search(r'http://127\.0\.0\.1:4010/v1', text), "Placeholder does not mention local proxy 4010"
