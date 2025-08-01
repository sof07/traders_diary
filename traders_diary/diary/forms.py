from django import forms
from .models import Trade, Asset, AssetCategory


class CategoryForm(forms.ModelForm):
    class Meta:
        model = AssetCategory
        fields = ['name']
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control'}),
        }


class AssetForm(forms.ModelForm):
    class Meta:
        model = Asset
        fields = [
            'name',
            'ticker',
            'category',
        ]
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control'}),
            'ticker': forms.TextInput(
                attrs={'class': 'form-control', 'placeholder': 'Пример: XRPUSDT'}
            ),
            'category': forms.Select(attrs={'class': 'form-control'}),
        }


class TradeForm(forms.ModelForm):
    class Meta:
        model = Trade
        fields = ['asset', 'date', 'type', 'quantity', 'price', 'currency']
        labels = {
            'asset': 'Актив',
            'date': 'Дата',
            'type': 'Тип сделки',
            'quantity': 'Количество',
            'price': 'Цена',
            'currency': 'Валюта',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['currency'] = forms.ChoiceField(
            choices=[('RUB', 'RUB'), ('USD', 'USD')],
            initial=self._get_default_currency(),
        )
        self.fields['date'] = forms.DateField(
            widget=forms.DateInput(attrs={'type': 'date'}), input_formats=['%Y-%m-%d']
        )

    def _get_default_currency(self):
        """
        Устанавливает валюту по умолчанию на основе категории актива.
        Если актив не выбран, возвращает 'RUB' или использует первый актив с категорией 'Крипта'.
        """
        if self.instance and hasattr(self.instance, 'asset') and self.instance.asset:
            asset = self.instance.asset
        elif 'asset' in self.data:
            asset_id = self.data.get('asset')
            asset = Asset.objects.get(id=asset_id) if asset_id else None
        else:
            # Если актив не выбран, проверяем первый актив с категорией 'Крипта'
            asset = (
                Asset.objects.filter(category__name__icontains='крипт').first()
                or Asset.objects.first()
            )

        if asset and asset.category and 'крипт' in asset.category.name.lower():
            return 'USD'
        return 'RUB'

    def clean(self):
        cleaned_data = super().clean()
        asset = cleaned_data.get('asset')
        new_asset_name = cleaned_data.get('new_asset_name')
        new_asset_ticker = cleaned_data.get('new_asset_ticker')
        new_asset_category = cleaned_data.get('new_asset_category')

        if not asset and not (
            new_asset_name and new_asset_ticker and new_asset_category
        ):
            raise forms.ValidationError(
                'Выберите существующий актив или заполните поля для нового актива.'
            )

        if not asset and new_asset_name and new_asset_ticker and new_asset_category:
            asset, created = Asset.objects.get_or_create(
                name=new_asset_name,
                ticker=new_asset_ticker.upper(),  # Приводим к верхнему регистру для стандарта
                category=new_asset_category,
            )
            cleaned_data['asset'] = asset
        return cleaned_data
