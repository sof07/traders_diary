from django.contrib import admin
from .models import Asset, Trade, CurrencyRate, AssetPrice

admin.site.register(Asset)
admin.site.register(Trade)
admin.site.register(CurrencyRate)
admin.site.register(AssetPrice)
