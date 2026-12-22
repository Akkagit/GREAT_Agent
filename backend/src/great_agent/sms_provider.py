"""PNVS transport and per-Windows-user credentials. No keys in application settings."""
import json
import os
from pathlib import Path
import re
import secrets
import tempfile

from .tools.credentials import protect, unprotect
from .tools.http_logging import private_http


def credential_path(root):
    return Path(root) / "deploy" / "local" / "registration-sms.dpapi"


def _validate(data):
    for field in ("access_id", "access_secret"):
        if not re.fullmatch(r"[\x21-\x7e]{8,256}", data[field]):
            raise ValueError("Invalid access credential")
    if (not 1 <= len(data["signature"]) <= 64 or not data["signature"].isprintable()
            or not re.fullmatch(r"[0-9A-Za-z_-]{1,64}", data["template"])
            or len(data["scheme"]) > 20 or not data["scheme"].isprintable()
            or not re.fullmatch("[0-9a-f]{64}", data["phone_key"])):
        raise ValueError("Invalid SMS configuration")


def load_credentials(root):
    data = json.loads(unprotect(credential_path(root).read_text(encoding="ascii")))
    _validate(data)
    return data


def save_credentials(root, access_id, access_secret, signature, template, scheme=""):
    """An AccessKey rotation must never change the phone uniqueness key."""
    path = credential_path(root)
    previous = load_credentials(root) if path.exists() else {}
    data = dict(access_id=access_id, access_secret=access_secret, signature=signature,
                template=template, scheme=scheme, phone_key=previous.get("phone_key") or secrets.token_hex(32))
    _validate(data)
    encrypted = protect(json.dumps(data))
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(encrypted.encode("ascii"))
    try:
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


class Pnvs:
    def __init__(self, credentials):
        from alibabacloud_dypnsapi20170525.client import Client
        from alibabacloud_tea_openapi.utils_models import Config
        self.client = Client(Config(access_key_id=credentials["access_id"],
                                    access_key_secret=credentials["access_secret"],
                                    endpoint="dypnsapi.aliyuncs.com", protocol="HTTPS"))
        self.signature = credentials["signature"]
        self.template = credentials["template"]
        self.scheme = credentials["scheme"] or None

    @staticmethod
    def _options():
        from darabonba.runtime import RuntimeOptions
        return RuntimeOptions(connect_timeout=3500, read_timeout=7500, autoretry=False, max_attempts=1)

    @staticmethod
    def _result(response):
        body = response.body
        if body.success is not True or body.code != "OK":
            raise RuntimeError("SMS service rejected request")
        return body.model

    def send(self, phone, reference):
        from alibabacloud_dypnsapi20170525.models import SendSmsVerifyCodeRequest
        request = SendSmsVerifyCodeRequest(
            country_code="86", phone_number=phone, sign_name=self.signature,
            scheme_name=self.scheme, template_code=self.template, out_id=reference,
            template_param='{"code":"##code##","min":"5"}', code_length=6, code_type=1,
            valid_time=300, interval=60, duplicate_policy=1, return_verify_code=False, auto_retry=0,
        )
        with private_http():
            self._result(self.client.send_sms_verify_code_with_options(request, self._options()))

    def check(self, phone, code, reference):
        from alibabacloud_dypnsapi20170525.models import CheckSmsVerifyCodeRequest
        request = CheckSmsVerifyCodeRequest(country_code="86", phone_number=phone, verify_code=code,
                                            out_id=reference, scheme_name=self.scheme)
        with private_http():
            result = self._result(self.client.check_sms_verify_code_with_options(request, self._options()))
        return result.verify_result == "PASS"
