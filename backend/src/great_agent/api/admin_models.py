"""Cloud profile management. Only connectivity probes are session-only POSTs."""
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from great_agent.api.usage import administrator
from great_agent.cloud_models import CloudModelError, Profile
from great_agent.web_auth import COOKIE

router = APIRouter(prefix='/api/v1/admin/models', dependencies=[Depends(administrator)])


class Authenticated(BaseModel):
    model_config = ConfigDict(extra='forbid')
    current_password: SecretStr = SecretStr('')


class Versioned(Authenticated):
    expected_version: int = Field(ge=1, strict=True)


class Toggle(Versioned):
    enabled: bool = Field(strict=True)


class Create(Profile):
    current_password: SecretStr = SecretStr('')


class Edit(Versioned):
    # Validate partial edits against the full Profile after merging in the locked version.
    model_config = ConfigDict(extra='allow')


class Draft(BaseModel):
    model_config = ConfigDict(extra='forbid')
    profile_id: str | None = Field(default=None, min_length=1, max_length=100)
    base_url: str = Field(min_length=1, max_length=2048)
    model_name: str = Field(min_length=1, max_length=200)
    api_key: SecretStr = SecretStr('')
    response_format: Literal['json_schema', 'json_object'] = 'json_schema'
    thinking: Literal['enabled', 'disabled'] | None = None


def _actor(request, body):
    user = request.app.state.web_auth_store.require_admin(
        request.cookies.get(COOKIE, ''), current_password=body.current_password.get_secret_value())
    return user['username']


@router.get('')
def overview(request: Request):
    return request.app.state.cloud_model_registry.overview()


@router.get('/audit')
def audit(request: Request, limit: int = Query(default=50, ge=1, le=200)):
    return {'items': request.app.state.cloud_model_registry.audit(limit)}


@router.patch('/service')
def service(request: Request, body: Toggle | Edit):
    # "service" is also a valid profile ID. Full profile edits include the immutable id.
    if isinstance(body, Edit):
        if body.model_extra.get('id') != 'service':
            raise CloudModelError('invalid_model_input', '请检查总开关参数。', 422)
        return update(request, 'service', body)
    return request.app.state.cloud_model_registry.toggle_service(body.enabled, body.expected_version, _actor(request, body))


@router.post('')
def create(request: Request, body: Create):
    return request.app.state.cloud_model_registry.save(body.model_dump(exclude={'current_password'}), _actor(request, body))


@router.post('/test-draft')
async def draft(request: Request, body: Draft):
    return await request.app.state.cloud_model_registry.probe(
        profile_id=body.profile_id, base_url=body.base_url, model_name=body.model_name,
        api_key=body.api_key.get_secret_value().strip(), thinking=body.thinking)


@router.patch('/{profile_id}')
def update(request: Request, profile_id: str, body: Edit):
    return request.app.state.cloud_model_registry.save(
        body.model_extra, _actor(request, body), profile_id, body.expected_version)


@router.patch('/{profile_id}/enabled')
def enabled(request: Request, profile_id: str, body: Toggle):
    return request.app.state.cloud_model_registry.change(
        profile_id, 'toggle', body.expected_version, _actor(request, body), body.enabled)


@router.post('/{profile_id}/default')
def default(request: Request, profile_id: str, body: Versioned):
    return request.app.state.cloud_model_registry.change(
        profile_id, 'set_default', body.expected_version, _actor(request, body))


@router.post('/{profile_id}/delete')
@router.delete('/{profile_id}')
def delete(request: Request, profile_id: str, body: Versioned):
    return request.app.state.cloud_model_registry.change(
        profile_id, 'delete', body.expected_version, _actor(request, body))


@router.post('/{profile_id}/test')
async def test(request: Request, profile_id: str):
    return await request.app.state.cloud_model_registry.probe(profile_id=profile_id, saved=True)
