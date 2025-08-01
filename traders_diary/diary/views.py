import logging
import requests
import xml.etree.ElementTree as ET
from typing import Dict, List, Optional, Tuple
from datetime import date, timedelta
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.db.models import Sum, Avg, F, Q
from django.core.cache import cache
from django.http import HttpRequest, HttpResponse
from django.db.models import Prefetch
from .models import Trade, Asset, CurrencyRate, AssetPrice, AssetCategory
from .forms import TradeForm, CategoryForm, AssetForm

logger: logging.Logger = logging.getLogger(__name__)

# Константы для кэширования
CACHE_TIMEOUT: int = 24 * 60 * 60  # 24 часа в секундах


def fetch_asset_prices(days_back: int = 0) -> None:
    """
    Обновляет цены активов через CoinGecko API с динамическим получением тикеров из базы.
    Если days_back > 0, запрашивает исторические цены за указанное количество дней.

    Логика:
    1. Получает все активы из базы и использует их name как CoinGecko ID.
    2. Выполняет запрос к CoinGecko API для текущих или исторических цен.
    3. Сохраняет цены в AssetPrice с кэшированием.

    Args:
        days_back: Количество дней назад для исторических данных (0 для текущей цены).
    """
    assets = Asset.objects.select_related('category').all()
    target_date = (date.today() - timedelta(days=days_back)).isoformat()

    if not assets:
        logger.warning('No assets found to fetch prices')
        return

    try:
        if days_back > 0:
            # Исторические данные для каждого актива
            for asset in assets:
                coin_id = asset.name.lower()
                url = f'https://api.coingecko.com/api/v3/coins/{coin_id}/market_chart'
                params = {'vs_currency': 'usd', 'days': days_back, 'interval': 'daily'}
                response = requests.get(url, params=params, timeout=10)
                response.raise_for_status()
                data = response.json()
                prices = data.get('prices', [])
                for price_data in prices:
                    price_date = date.fromtimestamp(price_data[0] / 1000).isoformat()
                    price_usd = price_data[1]
                    AssetPrice.objects.update_or_create(
                        asset=asset, date=price_date, defaults={'price': price_usd}
                    )
                    logger.info(
                        f'Updated historical price for {asset.name} on {price_date}: {price_usd} USD'
                    )
        else:
            # Текущие цены для всех активов
            coin_ids = [asset.name.lower() for asset in assets]
            ids_param = ','.join(coin_ids)
            url = f'https://api.coingecko.com/api/v3/simple/price?ids={ids_param}&vs_currencies=usd'
            response = requests.get(url, timeout=10)
            response.raise_for_status()
            data = response.json()
            logger.debug(f'API response: {data}')
            for asset in assets:
                coin_id = asset.name.lower()
                cache_key = f'asset_price_{asset.ticker}_{target_date}'
                price_usd = data.get(coin_id, {}).get('usd')
                if price_usd is not None and price_usd > 0:
                    cache.set(cache_key, price_usd, timeout=CACHE_TIMEOUT)
                    AssetPrice.objects.update_or_create(
                        asset=asset, date=target_date, defaults={'price': price_usd}
                    )
                    logger.info(
                        f'Updated price for {asset.name} ({asset.ticker}): {price_usd} USD'
                    )
                else:
                    logger.warning(
                        f'Invalid price data for {asset.name} ({asset.ticker}) (CoinGecko ID: {coin_id}): {data.get(coin_id)}'
                    )
                    last_price = (
                        AssetPrice.objects.filter(asset=asset).order_by('-date').first()
                    )
                    if last_price:
                        AssetPrice.objects.update_or_create(
                            asset=asset,
                            date=target_date,
                            defaults={'price': last_price.price},
                        )
                        logger.debug(
                            f'Used last known price for {asset.name} ({asset.ticker}): {last_price.price} USD'
                        )
                    else:
                        logger.error(
                            f'No price data available for {asset.name} ({asset.ticker}) (CoinGecko ID: {coin_id})'
                        )

    except (requests.RequestException, ValueError) as e:
        logger.warning(f'Error fetching prices: {str(e)}')
        for asset in assets:
            cache_key = f'asset_price_{asset.ticker}_{target_date}'
            last_price = (
                AssetPrice.objects.filter(asset=asset).order_by('-date').first()
            )
            if last_price:
                AssetPrice.objects.update_or_create(
                    asset=asset, date=target_date, defaults={'price': last_price.price}
                )
                logger.debug(
                    f'Used last known price for {asset.name} ({asset.ticker}): {last_price.price} USD'
                )
            else:
                logger.error(
                    f'No price data available for {asset.name} ({asset.ticker})'
                )


def fetch_currency_rate(date_str: str) -> Optional[float]:
    """
    Получает курс USD/RUB на указанную дату с приоритетом кэша и XML API ЦБ РФ.

    Источники:
    1. Кэш (24 часа)
    2. Модель CurrencyRate
    3. XML API Центробанка (http://www.cbr.ru/scripts/XML_daily.asp)
    4. Fallback: последний известный курс из БД

    Args:
        date_str: Дата в формате 'YYYY-MM-DD'

    Returns:
        Курс USD/RUB или None, если данные недоступны

    Raises:
        ValueError: Если date_str в неверном формате
    """
    cache_key: str = f'usd_rate_{date_str}'
    cached_rate = cache.get(cache_key)

    if cached_rate is not None:
        logger.debug(f'Using cached USD rate for {date_str}: {cached_rate} RUB')
        return cached_rate

    # Проверка в базе данных
    db_rate = CurrencyRate.objects.filter(date=date_str, currency='USD').first()
    if db_rate:
        cache.set(cache_key, db_rate.rate, timeout=24 * 60 * 60)  # 24 часа
        logger.debug(f'Using DB USD rate for {date_str}: {db_rate.rate} RUB')
        return db_rate.rate

    try:
        # Форматируем дату в формат DD/MM/YYYY для API ЦБ
        date_obj = date.fromisoformat(date_str)
        formatted_date = date_obj.strftime('%d/%m/%Y')

        # Запрос к XML API ЦБ РФ
        cbr_url = f'http://www.cbr.ru/scripts/XML_daily.asp?date_req={formatted_date}'
        logger.debug(f'Fetching USD rate from CBR for {date_str}')
        response = requests.get(cbr_url, timeout=5)
        response.raise_for_status()

        # Парсим XML
        root = ET.fromstring(response.content)
        for valute in root.findall('.//Valute'):
            if valute.find('CharCode').text == 'USD':
                # Курс в XML в формате строки с запятой, преобразуем в float
                rate_str = valute.find('Value').text.replace(',', '.')
                usd_rate = float(rate_str)

                # Сохраняем в модель и кэш
                CurrencyRate.objects.update_or_create(
                    currency='USD', date=date_str, defaults={'rate': usd_rate}
                )
                cache.set(cache_key, usd_rate, timeout=24 * 60 * 60)  # 24 часа
                logger.debug(f'Fetched USD rate for {date_str}: {usd_rate} RUB')
                return usd_rate

        logger.warning(f'USD rate not found in CBR XML response for {date_str}')
        raise ValueError('USD rate not found')

    except (requests.RequestException, ET.ParseError, ValueError) as e:
        logger.warning(f'Failed to fetch USD rate for {date_str}: {str(e)}')
        # Пытаемся взять последний известный курс из БД
        last_rate = (
            CurrencyRate.objects.filter(date__lte=date_str).order_by('-date').first()
        )
        if last_rate:
            cache.set(cache_key, last_rate.rate, timeout=24 * 60 * 60)  # 24 часа
            logger.debug(f'Using fallback rate for {date_str}: {last_rate.rate}')
            return last_rate.rate
        logger.error(f'No fallback rate available for {date_str}')
        return None


def get_current_usd_rate() -> float:
    """
    Получает актуальный курс USD/RUB на текущую дату.

    Источники:
    1. Кэш (24 часа)
    2. Модель CurrencyRate
    3. XML API Центробанка (http://www.cbr.ru/scripts/XML_daily.asp)
    4. Fallback: 75.0

    Returns:
        Актуальный курс USD/RUB
    """
    today: str = date.today().isoformat()
    cache_key: str = f'usd_rate_{today}'
    cached_rate = cache.get(cache_key)

    if cached_rate is not None:
        logger.debug(f'Using cached current USD rate: {cached_rate} RUB')
        return cached_rate

    # Проверка в базе данных
    db_rate = CurrencyRate.objects.filter(date=today, currency='USD').first()
    if db_rate:
        cache.set(cache_key, db_rate.rate, timeout=24 * 60 * 60)  # 24 часа
        logger.debug(f'Using DB current USD rate: {db_rate.rate} RUB')
        return db_rate.rate

    try:
        # Форматируем дату в формат DD/MM/YYYY для API ЦБ
        formatted_date = date.today().strftime('%d/%m/%Y')
        cbr_url = f'http://www.cbr.ru/scripts/XML_daily.asp?date_req={formatted_date}'
        logger.debug(f'Fetching current USD rate from CBR')
        response = requests.get(cbr_url, timeout=5)
        response.raise_for_status()

        # Парсим XML
        root = ET.fromstring(response.content)
        for valute in root.findall('.//Valute'):
            if valute.find('CharCode').text == 'USD':
                rate_str = valute.find('Value').text.replace(',', '.')
                usd_rate = float(rate_str)
                CurrencyRate.objects.update_or_create(
                    currency='USD', date=today, defaults={'rate': usd_rate}
                )
                cache.set(cache_key, usd_rate, timeout=24 * 60 * 60)  # 24 часа
                logger.debug(f'Fetched current USD rate: {usd_rate} RUB')
                return usd_rate

        logger.warning('USD rate not found in CBR XML response for today')
        raise ValueError('USD rate not found')

    except (requests.RequestException, ET.ParseError, ValueError) as e:
        logger.warning(f'Failed to fetch current USD rate: {str(e)}')
        fallback_rate = 75.0
        cache.set(cache_key, fallback_rate, timeout=24 * 60 * 60)  # 24 часа
        logger.error(f'Using fallback current USD rate: {fallback_rate} RUB')
        return fallback_rate


def calculate_fifo_metrics(asset: Asset, target_date: date) -> Dict[str, float]:
    """
    Рассчитывает метрики актива по методу FIFO (First-In-First-Out).

    Алгоритм:
    1. Все покупки сортируются по дате (старые сначала)
    2. Все продажи сортируются по дате
    3. Каждая продажа сопоставляется с покупками в порядке очереди

    Возвращаемые метрики:
    - remaining_quantity: Остаток актива на дату
    - realized_pnl: Реализованная прибыль (USD)
    - unrealized_pnl: Нереализованная прибыль (USD)
    - current_value: Текущая стоимость остатка (USD)
    - total_buy_cost: Общая стоимость покупок остатка

    Args:
        asset: Объект актива
        target_date: Дата расчета

    Returns:
        Словарь с рассчитанными метриками
    """
    buys = Trade.objects.filter(
        asset=asset, type='buy', date__lte=target_date
    ).order_by('date')
    sells = Trade.objects.filter(
        asset=asset, type='sell', date__lte=target_date
    ).order_by('date')

    buy_queue = []
    for buy in buys:
        buy_queue.append(
            {
                'quantity': buy.quantity,
                'price': buy.price,
                'date': buy.date,
                'exchange_rate': buy.exchange_rate or 75.0,
            }
        )

    total_realized_pnl = 0.0
    for sell in sells:
        sell_quantity_left = sell.quantity
        sell_pnl = 0.0  # Накопитель для общей прибыли продажи
        while sell_quantity_left > 0 and buy_queue:
            oldest_buy = buy_queue[0]
            if oldest_buy['quantity'] > sell_quantity_left:
                pnl = sell_quantity_left * (sell.price - oldest_buy['price'])
                sell_pnl += pnl
                total_realized_pnl += pnl
                oldest_buy['quantity'] -= sell_quantity_left
                sell_quantity_left = 0
            else:
                pnl = oldest_buy['quantity'] * (sell.price - oldest_buy['price'])
                sell_pnl += pnl
                total_realized_pnl += pnl
                sell_quantity_left -= oldest_buy['quantity']
                buy_queue.pop(0)
        # Сохраняем общую прибыль для этой продажи
        if sell_pnl != sell.realized_pnl:
            sell.realized_pnl = sell_pnl
            sell.save()

    remaining_quantity: float = sum(b['quantity'] for b in buy_queue)
    current_price = AssetPrice.objects.filter(asset=asset, date=target_date).first()
    current_value: float = 0.0
    unrealized_pnl: float = 0.0
    total_buy_cost: float = sum(b['quantity'] * b['price'] for b in buy_queue)

    if current_price and remaining_quantity > 0:
        current_value = remaining_quantity * current_price.price
        unrealized_pnl = current_value - total_buy_cost

    return {
        'remaining_quantity': remaining_quantity,
        'realized_pnl_usd': total_realized_pnl,
        'unrealized_pnl_usd': unrealized_pnl,
        'current_value_usd': current_value,
        'total_buy_cost': total_buy_cost,
    }


def dashboard(request: HttpRequest) -> HttpResponse:
    """
    Основное представление дашборда с расчетом всех метрик портфеля.
    """
    try:
        # Обновление текущих и исторических цен
        fetch_asset_prices()  # Текущие цены
        for days in [7, 30, 180, 365]:  # Исторические цены за периоды
            fetch_asset_prices(days)

        current_usd_rate = get_current_usd_rate()  # Актуальный курс на сегодня

        # Расчет метрик
        portfolio_value_usd: float = 0.0
        portfolio_value_rub: float = 0.0
        assets_data: Dict[str, Dict] = {}
        portfolio_performance = {
            '7d': {'rub': 0.0, 'usd': 0.0, 'percent': 0.0},
            '30d': {'rub': 0.0, 'usd': 0.0, 'percent': 0.0},
            '180d': {'rub': 0.0, 'usd': 0.0, 'percent': 0.0},
            '365d': {'rub': 0.0, 'usd': 0.0, 'percent': 0.0},
            'all': {'rub': 0.0, 'usd': 0.0, 'percent': 0.0},
        }

        # Получаем исторические данные для графика
        chart_dates, chart_values = generate_portfolio_history(30)

        assets = Asset.objects.select_related('category').prefetch_related(
            Prefetch('trade_set', queryset=Trade.objects.order_by('date')),
            'assetprice_set',
        )

        # Расчёт текущей стоимости и метрик по активам
        for asset in assets:
            metrics = calculate_fifo_metrics(asset, date.today())
            if not metrics:
                continue

            current_price = AssetPrice.objects.filter(
                asset=asset, date=date.today().isoformat()
            ).first()
            if not current_price:
                fetch_asset_prices()
                current_price = AssetPrice.objects.filter(
                    asset=asset, date=date.today().isoformat()
                ).first()
            metrics['current_price'] = current_price.price if current_price else 0.0

            if metrics['remaining_quantity'] > 0:
                metrics['average_buy_price'] = (
                    metrics['total_buy_cost'] / metrics['remaining_quantity']
                )
            else:
                metrics['average_buy_price'] = 0.0

            metrics['current_value_usd'] = (
                metrics['remaining_quantity'] * metrics['current_price']
            )
            metrics['current_value_rub'] = (
                metrics['current_value_usd'] * current_usd_rate
            )

            avg_historical_rate = (
                asset.trade_set.filter(type='buy').aggregate(Avg('exchange_rate'))[
                    'exchange_rate__avg'
                ]
                if asset.trade_set.filter(type='buy').exists()
                else 75.0
            )

            metrics['performance'] = {}
            total_invested_usd = metrics['total_buy_cost']
            total_invested_rub = (
                sum(
                    trade.quantity * trade.price * trade.exchange_rate
                    for trade in asset.trade_set.filter(type='buy')
                )
                if asset.trade_set.filter(type='buy').exists()
                else (total_invested_usd * avg_historical_rate)
            )

            periods = {'7d': 7, '30d': 30, '180d': 180, '365d': 365}
            for period_name, days in periods.items():
                past_date = date.today() - timedelta(days=days)
                past_metrics = calculate_fifo_metrics(asset, past_date)
                past_realized_pnl = sum(
                    trade.realized_pnl
                    for trade in asset.trade_set.filter(
                        date__lte=past_date, type='sell'
                    )
                )
                if past_metrics:
                    past_value_usd = (
                        past_metrics['current_value_usd'] + past_realized_pnl
                    )
                else:
                    past_value_usd = 0.0

                past_trades = asset.trade_set.filter(date__lte=past_date, type='buy')
                past_exchange_rate = (
                    past_trades.aggregate(Avg('exchange_rate'))['exchange_rate__avg']
                    or avg_historical_rate
                )

                current_realized_pnl = sum(
                    trade.realized_pnl
                    for trade in asset.trade_set.filter(
                        date__lte=date.today(), type='sell'
                    )
                )

                current_total = metrics['current_value_usd'] + current_realized_pnl
                total_change_usd = current_total - past_value_usd
                total_change_rub = (
                    (metrics['current_value_usd'] + current_realized_pnl)
                    * current_usd_rate
                ) - ((past_value_usd) * past_exchange_rate)
                percent_change = (
                    (total_change_usd / past_value_usd * 100)
                    if past_value_usd > 0
                    else 0.0
                )

                metrics['performance'][period_name] = {
                    'rub': round(total_change_rub, 2),
                    'usd': round(total_change_usd, 2),
                    'percent': round(percent_change, 2),
                }

            if total_invested_usd > 0:
                total_realized_pnl = sum(
                    trade.realized_pnl for trade in asset.trade_set.filter(type='sell')
                )
                total_return = metrics['current_value_usd'] + total_realized_pnl
                percent_change = (
                    ((total_return / total_invested_usd) - 1) * 100
                    if total_invested_usd > 0
                    else 0
                )
                metrics['performance']['all'] = {
                    'rub': round(
                        (
                            metrics['current_value_rub']
                            + total_realized_pnl * current_usd_rate
                        )
                        - total_invested_rub,
                        2,
                    ),
                    'usd': round(total_return - total_invested_usd, 2),
                    'percent': round(percent_change, 2),
                }
            else:
                metrics['performance']['all'] = {'rub': 0.0, 'usd': 0.0, 'percent': 0.0}

            portfolio_value_usd += metrics['current_value_usd']
            portfolio_value_rub += metrics['current_value_rub']
            assets_data[asset.name] = metrics
            metrics['asset'] = asset

        # Расчёт общей доходности портфеля
        all_buy_trades = Trade.objects.filter(type='buy')
        total_invested_usd = (
            sum(trade.quantity * trade.price for trade in all_buy_trades)
            if all_buy_trades.exists()
            else 0.0
        )
        total_invested_rub = (
            sum(
                trade.quantity * trade.price * trade.exchange_rate
                for trade in all_buy_trades
            )
            if all_buy_trades.exists()
            else (total_invested_usd * 75.0)
        )

        total_realized_pnl = sum(
            trade.realized_pnl for trade in Trade.objects.filter(type='sell')
        )
        current_total = portfolio_value_usd + total_realized_pnl
        total_return_usd = current_total - total_invested_usd
        total_return_rub = (
            portfolio_value_rub + total_realized_pnl * current_usd_rate
        ) - total_invested_rub

        if total_invested_usd > 0:
            portfolio_performance['all'] = {
                'rub': round(total_return_rub, 2),
                'usd': round(total_return_usd, 2),
                'percent': round(
                    ((current_total / total_invested_usd) - 1) * 100
                    if total_invested_usd > 0
                    else 0,
                    2,
                ),
            }

        for period_name, days in periods.items():
            past_date = date.today() - timedelta(days=days)
            past_value_usd = 0.0
            for asset in Asset.objects.all():
                past_metrics = calculate_fifo_metrics(asset, past_date)
                past_realized = sum(
                    trade.realized_pnl
                    for trade in asset.trade_set.filter(
                        date__lte=past_date, type='sell'
                    )
                )
                past_value_usd += past_metrics['current_value_usd'] + past_realized

            current_realized_pnl = sum(
                trade.realized_pnl
                for trade in Trade.objects.filter(date__lte=date.today(), type='sell')
            )

            current_total = portfolio_value_usd + current_realized_pnl
            total_change_usd = current_total - past_value_usd
            past_trades = Trade.objects.filter(date__lte=past_date, type='buy')
            past_exchange_rate = (
                past_trades.aggregate(Avg('exchange_rate'))['exchange_rate__avg']
                or 75.0
            )
            total_change_rub = (
                (portfolio_value_usd + current_realized_pnl) * current_usd_rate
            ) - (past_value_usd * past_exchange_rate)
            percent_change = (
                (total_change_usd / past_value_usd * 100) if past_value_usd > 0 else 0.0
            )

            portfolio_performance[period_name] = {
                'rub': round(total_change_rub, 2),
                'usd': round(total_change_usd, 2),
                'percent': round(percent_change, 2),
            }

        # Группировка по категориям
        categorized_assets = {}
        for asset_name, data in assets_data.items():
            category = (
                data['asset'].category.name
                if data['asset'].category
                else 'Без категории'
            )
            categorized_assets.setdefault(category, {})[asset_name] = data

        return render(
            request,
            'diary/dashboard.html',
            {
                'portfolio_value_rub': round(portfolio_value_rub, 2),
                'portfolio_value_usd': round(portfolio_value_usd, 2),
                'portfolio_performance': portfolio_performance,
                'categorized_assets': categorized_assets,
                'chart_dates': chart_dates,
                'chart_values': chart_values,
                'current_usd_rate': current_usd_rate,
            },
        )

    except Exception as e:
        logger.error(f'Dashboard error: {str(e)}', exc_info=True)
        messages.error(request, 'Ошибка при расчете данных')
        return redirect('trade_list')


def calculate_portfolio_value(target_date: date) -> float:
    """
    Рассчитывает стоимость портфеля на указанную дату

    Args:
        target_date: Дата для расчета

    Returns:
        Стоимость портфеля в USD на указанную дату
    """
    total_value = 0.0
    for asset in Asset.objects.all():
        metrics = calculate_fifo_metrics(asset, target_date)
        if metrics:
            total_value += metrics['current_value_usd']
    return total_value


def generate_portfolio_history(days: int = 30) -> Tuple[List[str], List[float]]:
    """
    Генерирует исторические данные портфеля за указанный период.

    Args:
        days: Количество дней для анализа

    Returns:
        Кортеж из двух списков:
        - Даты в формате 'YYYY-MM-DD'
        - Значения портфеля в RUB на каждую дату
    """
    dates = []
    values = []

    for day in range(days, 0, -1):
        target_date = date.today() - timedelta(days=day)
        date_str = target_date.isoformat()
        dates.append(date_str)

        total_value = 0.0
        for asset in Asset.objects.all():
            metrics = calculate_fifo_metrics(asset, target_date)
            if metrics:
                trades = asset.trade_set.filter(date__lte=target_date, type='buy')
                avg_exchange_rate = (
                    trades.aggregate(Avg('exchange_rate'))['exchange_rate__avg'] or 75.0
                )
                total_value += metrics['current_value_usd'] * avg_exchange_rate

        values.append(round(total_value, 2))

    return dates, values


def update_trade_exchange_rates() -> None:
    """
    Обновляет курсы обмена для всех сделок, где exchange_rate отсутствует.
    """
    trades = Trade.objects.filter(exchange_rate__isnull=True)
    for trade in trades:
        date_str: str = trade.date.strftime('%Y-%m-%d')
        rate: Optional[float] = fetch_currency_rate(date_str)
        if rate:
            trade.exchange_rate = rate
            trade.save()
            logger.debug(f'Обновлен курс для сделки от {date_str}: {rate}')
        else:
            logger.warning(
                f'Не удалось получить курс для сделки от {date_str}, установлен None'
            )


def fetch_currency_rates() -> None:
    """
    Обновляет курсы валют, используя реальный курс с сайта ЦБ РФ.
    """
    today: str = date.today().strftime('%Y-%m-%d')
    rate: Optional[float] = fetch_currency_rate(today)
    if rate:
        CurrencyRate.objects.update_or_create(
            currency='USD', date=today, defaults={'rate': rate}
        )
        logger.debug(f'Обновлен курс USD: {rate} RUB для {today}')


def calculate_asset_metrics(asset: Asset, date: date) -> Optional[Dict[str, float]]:
    """
    Рассчитывает метрики актива без FIFO метода.

    Args:
        asset: Объект актива
        date: Дата расчета

    Returns:
        Словарь с метриками или None, если данных недостаточно
    """
    trades = Trade.objects.filter(asset=asset, date__lte=date)
    if not trades.exists():
        return None

    buy_quantity = (
        trades.filter(type='buy').aggregate(Sum('quantity'))['quantity__sum'] or 0
    )
    sell_quantity = (
        trades.filter(type='sell').aggregate(Sum('quantity'))['quantity__sum'] or 0
    )
    net_quantity = buy_quantity - sell_quantity

    price = AssetPrice.objects.filter(asset=asset, date=date).first()
    if not price and date == date.today():
        fetch_asset_prices()
        price = AssetPrice.objects.filter(asset=asset, date=date).first()
    if not price:
        avg_price = trades.aggregate(Avg('price'))['price__avg']
        price = (
            AssetPrice(asset=asset, date=date, price=avg_price) if avg_price else None
        )
    if not price:
        return None

    avg_exchange_rate = (
        trades.aggregate(Avg('exchange_rate'))['exchange_rate__avg'] or 75.0
    )

    current_value_usd = net_quantity * price.price if net_quantity > 0 else 0
    current_value_rub = current_value_usd * avg_exchange_rate

    # Стоимость покупки для расчета доходности
    total_purchase_cost = (
        sum(trade.quantity * trade.price for trade in trades.filter(type='buy'))
        if net_quantity > 0
        else 0
    )

    periods = {'7d': 7, '1m': 30, '6m': 180, '1y': 365}
    gains = {}
    for period_name, days in periods.items():
        past_date = date - timedelta(days=days)
        past_trades = Trade.objects.filter(asset=asset, date__lte=past_date)

        if past_trades.exists():
            past_buy_cost = sum(
                trade.quantity * trade.price for trade in past_trades.filter(type='buy')
            )
            past_sell_cost = sum(
                trade.quantity * trade.price
                for trade in past_trades.filter(type='sell')
            )
            base_value_usd = (
                past_buy_cost - past_sell_cost if past_buy_cost > past_sell_cost else 0
            )
        else:
            base_value_usd = 0

        gain_usd = current_value_usd - total_purchase_cost
        gain_rub = gain_usd * avg_exchange_rate

        if total_purchase_cost > 0:
            gain_percent = (gain_usd / total_purchase_cost) * 100
        else:
            gain_percent = 0

        gains[period_name] = {'usd': gain_usd, 'rub': gain_rub, 'percent': gain_percent}

    return {
        'quantity': net_quantity,
        'value_rub': current_value_rub,
        'value_usd': current_value_usd,
        'gains': gains,
        'current_price': price.price if price else None,
    }


def trade_list(request: HttpRequest) -> HttpResponse:
    """
    Отображает список всех сделок.
    """
    trades = Trade.objects.all()
    return render(request, 'diary/trade_list.html', {'trades': trades})


def trade_create(request: HttpRequest) -> HttpResponse:
    """
    Обрабатывает создание новой сделки, запрашивая курс USD/RUB на дату, если он отсутствует.
    """
    if request.method == 'POST':
        form = TradeForm(request.POST)
        if form.is_valid():
            trade = form.save(commit=False)
            date_str: str = trade.date.strftime('%Y-%m-%d')
            if trade.exchange_rate is None:
                trade.exchange_rate = (
                    fetch_currency_rate(date_str) or 75.0
                )  # Fallback на 75.0
                logger.debug(
                    f'Set exchange rate for trade on {date_str}: {trade.exchange_rate}'
                )
            trade.save()
            messages.success(request, 'Сделка успешно добавлена!')
            return redirect('trade_list')
    else:
        form = TradeForm()
    return render(request, 'diary/trade_form.html', {'form': form})


def trade_edit(request: HttpRequest, pk: int) -> HttpResponse:
    """
    Обрабатывает редактирование существующей сделки, запрашивая курс USD/RUB на дату, если он отсутствует.
    """
    trade = get_object_or_404(Trade, pk=pk)
    if request.method == 'POST':
        form = TradeForm(request.POST, instance=trade)
        if form.is_valid():
            trade = form.save(commit=False)
            date_str: str = trade.date.strftime('%Y-%m-%d')
            if trade.exchange_rate is None:
                trade.exchange_rate = (
                    fetch_currency_rate(date_str) or 75.0
                )  # Fallback на 75.0
                logger.debug(
                    f'Set exchange rate for trade on {date_str}: {trade.exchange_rate}'
                )
            trade.save()
            messages.success(request, 'Сделка успешно обновлена!')
            return redirect('trade_list')
    else:
        form = TradeForm(instance=trade)
    return render(request, 'diary/trade_form.html', {'form': form})


def trade_delete(request: HttpRequest, pk: int) -> HttpResponse:
    """
    Обрабатывает удаление сделки.
    """
    trade = get_object_or_404(Trade, pk=pk)
    if request.method == 'POST':
        trade.delete()
        messages.success(request, 'Сделка успешно удалена!')
        return redirect('trade_list')
    return render(request, 'diary/trade_confirm_delete.html', {'trade': trade})


def category_list(request: HttpRequest) -> HttpResponse:
    """
    Отображает список всех категорий.
    """
    categories = AssetCategory.objects.all()
    return render(request, 'diary/category_list.html', {'categories': categories})


def category_create(request: HttpRequest) -> HttpResponse:
    """
    Обрабатывает создание новой категории.
    """
    if request.method == 'POST':
        form = CategoryForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, 'Категория успешно добавлена!')
            return redirect('category_list')
    else:
        form = CategoryForm()
    return render(request, 'diary/category_form.html', {'form': form})


def category_edit(request: HttpRequest, pk: int) -> HttpResponse:
    """
    Обрабатывает редактирование существующей категории.
    """
    category = get_object_or_404(AssetCategory, pk=pk)
    if request.method == 'POST':
        form = CategoryForm(request.POST, instance=category)
        if form.is_valid():
            form.save()
            messages.success(request, 'Категория успешно обновлена!')
            return redirect('category_list')
    else:
        form = CategoryForm(instance=category)
    return render(request, 'diary/category_form.html', {'form': form})


def category_delete(request: HttpRequest, pk: int) -> HttpResponse:
    """
    Обрабатывает удаление категории.
    """
    category = get_object_or_404(AssetCategory, pk=pk)
    if request.method == 'POST':
        category.delete()
        messages.success(request, 'Категория успешно удалена!')
        return redirect('category_list')
    return render(request, 'diary/category_confirm_delete.html', {'category': category})


def asset_list(request: HttpRequest) -> HttpResponse:
    """
    Отображает список всех активов.
    """
    assets = Asset.objects.all()
    return render(request, 'diary/asset_list.html', {'assets': assets})


def asset_create(request: HttpRequest) -> HttpResponse:
    """
    Обрабатывает создание нового актива.
    """
    if request.method == 'POST':
        form = AssetForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, 'Актив успешно добавлен!')
            return redirect('asset_list')
    else:
        form = AssetForm()
    return render(request, 'diary/asset_form.html', {'form': form})


def asset_edit(request: HttpRequest, pk: int) -> HttpResponse:
    """
    Обрабатывает редактирование существующего актива.
    """
    asset = get_object_or_404(Asset, pk=pk)
    if request.method == 'POST':
        form = AssetForm(request.POST, instance=asset)
        if form.is_valid():
            form.save()
            messages.success(request, 'Актив успешно обновлен!')
            return redirect('asset_list')
    else:
        form = AssetForm(instance=asset)
    return render(request, 'diary/asset_form.html', {'form': form})


def asset_delete(request: HttpRequest, pk: int) -> HttpResponse:
    """
    Обрабатывает удаление актива.
    """
    asset = get_object_or_404(Asset, pk=pk)
    if request.method == 'POST':
        asset.delete()
        messages.success(request, 'Актив успешно удален!')
        return redirect('asset_list')
    return render(request, 'diary/asset_confirm_delete.html', {'asset': asset})
