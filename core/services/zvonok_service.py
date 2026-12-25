import logging

import requests

from Putevka import settings

import config
from structured_logging import event_log

logger = logging.getLogger(__name__)


def _log_api_failure(operation, error):
    response = getattr(error, "response", None)
    event_log(
        logger, logging.ERROR, "zvonok_api_failure",
        operation=operation,
        upstream_status=getattr(response, "status_code", None),
        error_type=type(error).__name__,
    )


def initiate_zvonok_verification(phone, pincode=None):
    url = config.ZVONOK_API_INITIATE_URL
    data = {
        'public_key': config.PUBLIC_KEY_CALL,
        'phone': phone,
        'campaign_id': config.CAMPAIGN_ID,
    }
    if pincode:
        data['pincode'] = pincode

    try:
        response = requests.post(url, data=data)
        response.raise_for_status()
        return response.json()
    except requests.exceptions.HTTPError as e:
        _log_api_failure("initiate", e)
        status = getattr(e.response, "status_code", None)
        message = f"Ошибка сервиса звонков: {status}. Пожалуйста, попробуйте позже." if status else (
            "Ошибка сервиса звонков. Пожалуйста, попробуйте позже."
        )
        return {
            "status": "error",
            "message": message,
        }
    except requests.exceptions.RequestException as e:
        _log_api_failure("initiate", e)
        return {
            "status": "error",
            "message": "Не удалось подключиться к сервису звонков. Пожалуйста, проверьте интернет-соединение или попробуйте позже."
        }
    except Exception as e:
        _log_api_failure("initiate", e)
        return {
            "status": "error",
            "message": "Произошла непредвиденная ошибка. Пожалуйста, попробуйте позже."
        }


def poll_zvonok_status(phone):
    url = config.ZVONOK_API_POLLING_URL
    params = {
        'public_key': config.PUBLIC_KEY_CALL,
        'phone': phone,
        'campaign_id': config.CAMPAIGN_ID
    }
    try:
        response = requests.get(url, params=params)
        response.raise_for_status()
        return response.json() if (isinstance(response.json(), dict)) else response.json()[0]
    except requests.exceptions.RequestException as e:
        _log_api_failure("poll", e)
        return None
