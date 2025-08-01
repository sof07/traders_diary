from django.db import models


class AssetCategory(models.Model):
    name = models.CharField(max_length=50, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name


class Asset(models.Model):
    name = models.CharField(max_length=100)
    ticker = models.CharField(
        max_length=20, unique=True, help_text='Тикер с парой торговли, например XRPUSDT'
    )
    category = models.ForeignKey(
        AssetCategory, on_delete=models.SET_NULL, null=True, blank=True
    )

    def __str__(self):
        return self.name


class Trade(models.Model):
    asset = models.ForeignKey(Asset, on_delete=models.CASCADE)
    date = models.DateField()
    type = models.CharField(max_length=4, choices=[('buy', 'Buy'), ('sell', 'Sell')])
    quantity = models.FloatField()
    price = models.FloatField()
    currency = models.CharField(
        max_length=3, choices=[('USD', 'USD'), ('RUB', 'RUB')], default='USD'
    )
    exchange_rate = models.FloatField(null=True, blank=True)
    realized_pnl = models.FloatField(null=True, blank=True, default=0.0)  # Новое поле

    def __str__(self):
        return f'{self.type} {self.quantity} of {self.asset.name} at {self.price} USD'


class AssetPrice(models.Model):
    asset = models.ForeignKey(Asset, on_delete=models.CASCADE)
    date = models.DateField()
    price = models.FloatField()

    class Meta:
        unique_together = ('asset', 'date')


class CurrencyRate(models.Model):
    currency = models.CharField(max_length=3)
    date = models.DateField()
    rate = models.FloatField()

    class Meta:
        unique_together = ('currency', 'date')
