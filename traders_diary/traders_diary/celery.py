from celery import Celery

# Установка переменной окружения для Django
import os

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'traders_diary.settings')

app = Celery('traders_diary')

# Загрузка конфигурации из settings.py
app.config_from_object('django.conf:settings', namespace='CELERY')

# Автоматическое обнаружение задач в приложениях
app.autodiscover_tasks()


@app.task
def update_market_data():
    from diary.views import fetch_asset_prices, fetch_currency_rates

    fetch_asset_prices()
    fetch_currency_rates()
