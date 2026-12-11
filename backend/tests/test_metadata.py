"""Upload metadata: validation, retry behaviour and API editing."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.exceptions import LLMError
from app.db.models import Clip, Project
from app.db.session import init_db, session_scope
from app.main import app
from app.schemas.metadata import MetadataDraft, UploadMetadata, clean_hashtags
from app.services.llm.base import LLMResponse
from app.services.metadata_generator import (
    generate_metadata,
    metadata_fingerprint,
    metadata_is_fresh,
    parse_metadata,
)


def _valid_payload() -> dict:
    return {
        "titles": ["First option", "Second option", "Third option"],
        "description": "A short, accurate description.",
        "tags": ["tag one", "tag two"],
        "keywords": {
            "primary": ["core topic"],
            "secondary": ["supporting topic"],
            "long_tail": ["how to do the core topic"],
        },
        "hashtags": ["#Topic", "#Niche"],
    }


class FakeProvider:
    name = "fake"

    def __init__(self, responses: list[str]):
        self.model = "fake-model"
        self._responses = list(responses)
        self.prompts: list[str] = []

    def complete_json(self, system_prompt, user_prompt, *, temperature=0.35, max_tokens=4000):
        self.prompts.append(user_prompt)
        text = self._responses.pop(0)
        return LLMResponse(text=text, provider="fake", model=self.model, latency_ms=1)

    def health(self):
        return True, "ok"


def test_draft_requires_multiple_title_options():
    with pytest.raises(ValidationError):
        MetadataDraft.model_validate({"titles": ["Only one"], "description": "Body"})


def test_tags_and_hashtags_are_normalized_and_deduplicated():
    draft = MetadataDraft.model_validate(
        {
            **_valid_payload(),
            "tags": ["#AI", "ai", "video editing", "video editing"],
            "hashtags": ["ai", "#Video Editing", "AI", "not a hashtag!"],
        }
    )
    assert draft.tags == ["AI", "video editing"]
    assert draft.hashtags == ["#ai", "#VideoEditing", "#notAHashtag"]
    assert clean_hashtags(["#One", "one", "Two"]) == ["#One", "#Two"]


def test_upload_metadata_clamps_title_selection_and_requires_content():
    metadata = UploadMetadata.model_validate(
        {**_valid_payload(), "selected_title": 99, "platform": "tiktok"}
    )
    assert metadata.selected_title == 2
    assert metadata.preferred_title == "Third option"
    with pytest.raises(ValidationError):
        UploadMetadata.model_validate({**_valid_payload(), "titles": []})
    with pytest.raises(ValidationError):
        UploadMetadata.model_validate({**_valid_payload(), "description": ""})


def test_generate_metadata_returns_validated_platform_variant():
    provider = FakeProvider([json.dumps(_valid_payload())])
    result = generate_metadata(
        "This is the clip transcript.",
        title="Working title",
        platform="instagram_reels",
        provider=provider,
    )
    assert result.platform == "instagram_reels"
    assert len(result.titles) == 3
    assert result.tags == ["tag one", "tag two"]
    assert "Instagram Reels" in provider.prompts[0]


def test_description_preserves_paragraph_breaks():
    draft = MetadataDraft.model_validate(
        {
            **_valid_payload(),
            "description": "First line.\n\nSecond paragraph.\n\n\n\nThird paragraph.",
        }
    )
    assert draft.description == "First line.\n\nSecond paragraph.\n\nThird paragraph."


def test_generate_metadata_appends_missing_hashtags_to_description():
    payload = {
        **_valid_payload(),
        "description": "A short, accurate description without tags.",
        "hashtags": ["#Shorts", "#VideoEditing"],
    }
    provider = FakeProvider([json.dumps(payload)])
    result = generate_metadata("Transcript text.", title="Title", platform="youtube_shorts", provider=provider)
    assert result.description.endswith("#Shorts #VideoEditing")
    assert result.hashtags == ["#Shorts", "#VideoEditing"]


def test_generate_metadata_does_not_duplicate_existing_description_hashtags():
    payload = {
        **_valid_payload(),
        "description": "A short, accurate description.\n\n#Shorts #VideoEditing",
        "hashtags": ["#Shorts", "#VideoEditing"],
    }
    provider = FakeProvider([json.dumps(payload)])
    result = generate_metadata("Transcript text.", title="Title", platform="youtube_shorts", provider=provider)
    assert result.description.count("#Shorts") == 1
    assert result.description.count("#VideoEditing") == 1


def test_generate_metadata_repairs_one_malformed_response():
    provider = FakeProvider(
        [
            json.dumps({"titles": ["Only one"], "description": "Missing options"}),
            json.dumps(_valid_payload()),
        ]
    )
    result = generate_metadata("Transcript text.", title="Title", platform="tiktok", provider=provider)
    assert result.titles[1] == "Second option"
    assert len(provider.prompts) == 2
    assert "VALIDATION ERROR" in provider.prompts[1]


def test_generate_metadata_fails_after_repair_attempt():
    provider = FakeProvider(["not json", "still not json"])
    with pytest.raises(LLMError) as excinfo:
        generate_metadata("Transcript text.", title="Title", platform="tiktok", provider=provider)
    assert excinfo.value.code == "METADATA_GENERATION_FAILED"
    assert len(provider.prompts) == 2


def test_metadata_freshness_tracks_transcript_platform_and_model():
    metadata = UploadMetadata.model_validate(_valid_payload())
    metadata.platform = "youtube_shorts"
    metadata.model = "fake-model"
    metadata.prompt_version = "v1"
    metadata.fingerprint = metadata_fingerprint("some transcript", "youtube_shorts", "fake-model", "v1")

    assert metadata_is_fresh(metadata, "some transcript", "youtube_shorts")
    assert not metadata_is_fresh(metadata, "different transcript", "youtube_shorts")
    assert not metadata_is_fresh(metadata, "some transcript", "tiktok")
    assert parse_metadata(metadata.model_dump(mode="json")) is not None
    assert parse_metadata({"titles": []}) is None


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def clip_with_metadata():
    init_db()
    with session_scope() as db:
        project = Project(title="Metadata API test", status="READY")
        db.add(project)
        db.flush()
        metadata = UploadMetadata.model_validate(
            {
                **_valid_payload(),
                "platform": "youtube_shorts",
                "model": "fake-model",
                "prompt_version": "v1",
                "fingerprint": "fingerprint",
            }
        )
        clip = Clip(
            project_id=project.id,
            start=0,
            end=30,
            duration=30,
            title="Rendered clip",
            transcript="This is the transcript used for metadata.",
            status="COMPLETED",
            upload_metadata_json=metadata.model_dump(mode="json"),
            metadata_status="COMPLETED",
            metadata_platform="youtube_shorts",
        )
        db.add(clip)
        db.flush()
        project_id, clip_id = project.id, clip.id

    yield clip_id

    with session_scope() as db:
        project = db.get(Project, project_id)
        if project is not None:
            db.delete(project)


def test_get_metadata_endpoint(client, clip_with_metadata):
    response = client.get(f"/api/clips/{clip_with_metadata}/metadata")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "COMPLETED"
    assert payload["platform"] == "youtube_shorts"
    assert len(payload["metadata"]["titles"]) == 3


def test_patch_metadata_persists_edits(client, clip_with_metadata):
    response = client.patch(
        f"/api/clips/{clip_with_metadata}/metadata",
        json={
            "titles": ["Edited A", "Edited B", "Edited C"],
            "selected_title": 2,
            "description": "Edited description",
            "tags": ["edited tag", "another tag"],
            "hashtags": ["#Edited", "#Another"],
        },
    )
    assert response.status_code == 200
    metadata = response.json()["metadata"]
    assert metadata["description"] == "Edited description"
    assert metadata["selected_title"] == 2
    assert metadata["hashtags"] == ["#Edited", "#Another"]

    fetched = client.get(f"/api/clips/{clip_with_metadata}/metadata").json()
    assert fetched["metadata"]["titles"][2] == "Edited C"
    assert fetched["metadata"]["selected_title"] == 2


def test_patch_metadata_rejects_empty_titles(client, clip_with_metadata):
    response = client.patch(
        f"/api/clips/{clip_with_metadata}/metadata",
        json={"titles": []},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_METADATA"


def test_generate_metadata_endpoint_requires_transcript(client):
    with session_scope() as db:
        project = Project(title="No transcript metadata", status="READY")
        db.add(project)
        db.flush()
        clip = Clip(project_id=project.id, start=0, end=10, duration=10, title="Empty", status="COMPLETED")
        db.add(clip)
        db.flush()
        project_id, clip_id = project.id, clip.id

    response = client.post(f"/api/clips/{clip_id}/metadata/generate", json={"force": True})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "TRANSCRIPT_MISSING"

    with session_scope() as db:
        project = db.get(Project, project_id)
        if project is not None:
            db.delete(project)
