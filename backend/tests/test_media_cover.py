"""cover-image 媒体管线接入与发布页封面回链测试。"""

import dataclasses
import json
import uuid

import pytest_asyncio
from sqlalchemy import select

from app.config import get_settings
from app.llm.types import Usage
from app.models.base import DEFAULT_TENANT_ID
from app.models.media import MediaJob
from app.models.project import Content, ContentVersion, Project
from app.models.tenant import Tenant
from app.queue import get_queue
from app.services import media as media_module
from app.services.media import create_media_job, run_media_job
from app.skills.manifest import LoadedSkill
from app.skills.registry import get_registry
from app.storage import Storage

# 桩后处理脚本：直接产出 cover-image 的 files 契约，跳过 Pillow 渲染
_STUB_SCRIPT = (
    "import json, os, sys\n"
    "from pathlib import Path\n"
    "payload = json.load(sys.stdin)\n"
    "out = Path(os.environ['OUTPUTS_DIR']) / 'cover-stub'\n"
    "out.mkdir(parents=True, exist_ok=True)\n"
    "path = out / 'cover.png'\n"
    "path.write_bytes(b'fake-cover')\n"
    "print(json.dumps({\n"
    "    'title': payload['inputs']['title'],\n"
    "    'files': [{'name': 'cover.png', 'path': str(path), 'kind': 'image'}],\n"
    "    'cover': 'cover.png',\n"
    "}))\n"
)


class FakeGateway:
    last_usage = Usage(4, 6)

    async def complete(self, messages, **kwargs):
        return json.dumps(
            {"image_prompt": "山水留白封面", "negative_prompt": "text"}, ensure_ascii=False
        )


class FakeQueue:
    def __init__(self):
        self.jobs: list[tuple[str, str]] = []

    async def enqueue_job(self, name: str, job_id: str) -> None:
        self.jobs.append((name, job_id))


@pytest_asyncio.fixture(autouse=True)
async def _default_tenant(db_session):
    db_session.add(
        Tenant(
            id=DEFAULT_TENANT_ID,
            name="默认租户",
            slug="default",
            status="active",
        )
    )
    await db_session.commit()
    yield


def _setup(tmp_path, monkeypatch):
    from app.main import app
    from app.storage import get_storage

    monkeypatch.setenv("OUTPUTS_DIR", str(tmp_path / "outputs"))
    get_settings.cache_clear()
    registry = get_registry()
    skill = registry.get("cover-image")
    stub = tmp_path / "stub_cover.py"
    stub.write_text(_STUB_SCRIPT, encoding="utf-8")
    patched = LoadedSkill(
        manifest=dataclasses.replace(skill.manifest, postprocess=str(stub)),
        prompt=skill.prompt,
    )
    monkeypatch.setattr(
        registry, "_skills", {**registry._skills, "cover-image": patched}
    )
    storage = Storage(tmp_path / "storage")
    queue = FakeQueue()
    app.dependency_overrides[get_registry] = lambda: registry
    app.dependency_overrides[get_storage] = lambda: storage
    app.dependency_overrides[get_queue] = lambda: queue

    async def fake_gateway(session, tenant_id):
        return FakeGateway()

    monkeypatch.setattr(media_module, "load_gateway_default", fake_gateway)

    async def fake_generate_image(
        prompt, *, size, negative_prompt=None, session, tenant_id, **kw
    ):
        return {"path": str(tmp_path / "base.png"), "width": size[0], "height": size[1]}

    monkeypatch.setattr("app.skills.executor.generate_image", fake_generate_image)
    return registry, storage, queue


def _teardown(monkeypatch):
    from app.main import app
    from app.skills.registry import get_registry
    from app.storage import get_storage

    app.dependency_overrides.pop(get_registry, None)
    app.dependency_overrides.pop(get_storage, None)
    app.dependency_overrides.pop(get_queue, None)
    monkeypatch.delenv("OUTPUTS_DIR", raising=False)
    get_settings.cache_clear()


async def _create_project(client, title: str) -> str:
    project = (await client.post("/api/projects", json={"title": title})).json()
    return project["id"]


async def _create_content(client, project_id: str, title: str) -> str:
    content = (
        await client.post(
            f"/api/projects/{project_id}/contents",
            json={"platform": "wechat", "kind": "article", "title": title, "body": "正文"},
        )
    ).json()
    return content["id"]


async def test_create_cover_media_job(client, tmp_path, monkeypatch):
    _, _, queue = _setup(tmp_path, monkeypatch)
    try:
        project_id = await _create_project(client, "封面")
        resp = await client.post(
            f"/api/projects/{project_id}/media/cover-image",
            json={"title": "储能指南", "style": "杂志简约", "ratio": "wechat_cover"},
        )
        assert resp.status_code == 202, resp.text
        body = resp.json()
        assert body["skill_id"] == "cover-image"
        assert body["status"] == "queued"
        assert body["project_id"] == project_id
        assert queue.jobs == [("process_media_job", body["id"])]
    finally:
        _teardown(monkeypatch)


async def test_create_cover_requires_title(client, tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    try:
        project_id = await _create_project(client, "封面校验")
        resp = await client.post(
            f"/api/projects/{project_id}/media/cover-image",
            json={"style": "杂志简约", "ratio": "wechat_cover"},
        )
        assert resp.status_code == 422, resp.text
        assert resp.json()["code"] == "skill_inputs_invalid"
    finally:
        _teardown(monkeypatch)


async def test_cover_job_produces_image_content_and_links_version(
    db_session, tmp_path, monkeypatch
):
    registry, storage, _ = _setup(tmp_path, monkeypatch)
    try:
        project = Project(tenant_id=DEFAULT_TENANT_ID, title="封面项目")
        db_session.add(project)
        await db_session.flush()
        article = Content(
            tenant_id=DEFAULT_TENANT_ID,
            project_id=project.id,
            platform="wechat",
            kind="article",
            title="储能指南",
            current_version=1,
        )
        db_session.add(article)
        await db_session.flush()
        version = ContentVersion(
            tenant_id=DEFAULT_TENANT_ID,
            content_id=article.id,
            version=1,
            title="储能指南",
            body="正文",
            source="manual",
        )
        db_session.add(version)
        await db_session.commit()

        job = await create_media_job(
            session=db_session,
            registry=registry,
            tenant_id=DEFAULT_TENANT_ID,
            project=project,
            skill_id="cover-image",
            payload={
                "title": "储能指南",
                "style": "杂志简约",
                "ratio": "wechat_cover",
                "link_content_id": str(article.id),
            },
        )
        processed = await run_media_job(
            session=db_session,
            job_id=job.id,
            registry=registry,
            storage=storage,
        )
        assert processed.status == "succeeded", processed.error_message

        image_content = (
            await db_session.execute(select(Content).where(Content.kind == "image"))
        ).scalar_one()
        assert image_content.title == "储能指南"
        assert image_content.platform == "wechat"
        assert str(image_content.id) == str(processed.content_id)

        await db_session.refresh(version)
        cover = version.meta["cover"]
        assert cover == f"media/{processed.skill_run_id}/cover.png"
        blob = storage.read_bytes(str(project.id), cover)
        assert blob == b"fake-cover"
    finally:
        _teardown(monkeypatch)


async def test_cover_job_with_missing_link_content_still_succeeds(
    db_session, tmp_path, monkeypatch
):
    registry, storage, _ = _setup(tmp_path, monkeypatch)
    try:
        project = Project(tenant_id=DEFAULT_TENANT_ID, title="无关联封面")
        db_session.add(project)
        await db_session.commit()
        job = await create_media_job(
            session=db_session,
            registry=registry,
            tenant_id=DEFAULT_TENANT_ID,
            project=project,
            skill_id="cover-image",
            payload={
                "title": "储能指南",
                "style": "杂志简约",
                "ratio": "wechat_cover",
                "link_content_id": str(uuid.uuid4()),
            },
        )
        processed = await run_media_job(
            session=db_session,
            job_id=job.id,
            registry=registry,
            storage=storage,
        )
        assert processed.status == "succeeded", processed.error_message
    finally:
        _teardown(monkeypatch)


async def test_list_media_includes_image(client, db_session, tmp_path, monkeypatch):
    registry, storage, _ = _setup(tmp_path, monkeypatch)
    try:
        project_id = await _create_project(client, "封面列表")
        created = await client.post(
            f"/api/projects/{project_id}/media/cover-image",
            json={"title": "储能指南", "style": "杂志简约", "ratio": "wechat_cover"},
        )
        job = created.json()
        await run_media_job(
            session=db_session,
            job_id=job["id"],
            registry=registry,
            storage=storage,
        )

        listed = await client.get(f"/api/projects/{project_id}/media")
        assert listed.status_code == 200
        items = listed.json()["items"]
        assert len(items) == 1
        assert items[0]["kind"] == "image"
        assert items[0]["cover"].endswith("cover.png")
    finally:
        _teardown(monkeypatch)


async def test_publish_job_cover_route(client, db_session, tmp_path, monkeypatch):
    registry, storage, queue = _setup(tmp_path, monkeypatch)
    try:
        project_id = await _create_project(client, "封面发布")
        content_id = await _create_content(client, project_id, "储能指南")
        account = (
            await client.post(
                "/api/accounts",
                json={
                    "platform": "wechat",
                    "name": "封面账号",
                    "credential": {"app_id": "wx-cover", "app_secret": "cover-secret"},
                },
            )
        ).json()
        job = (
            await client.post(
                "/api/publish/jobs",
                json={
                    "content_id": content_id,
                    "platform": "wechat",
                    "account_id": account["id"],
                },
            )
        ).json()

        resp = await client.post(
            f"/api/publish/jobs/{job['id']}/cover",
            json={"style": "杂志简约", "ratio": "wechat_cover"},
        )
        assert resp.status_code == 202, resp.text
        body = resp.json()
        assert body["skill_id"] == "cover-image"
        assert body["status"] == "queued"
        assert body["project_id"] == project_id
        assert queue.jobs[-1] == ("process_media_job", body["id"])

        # 任务完成后封面回链到发布内容当前版本
        processed = await run_media_job(
            session=db_session,
            job_id=body["id"],
            registry=registry,
            storage=storage,
        )
        assert processed.status == "succeeded", processed.error_message
        linked = (
            await db_session.execute(
                select(ContentVersion).where(
                    ContentVersion.content_id == uuid.UUID(content_id),
                    ContentVersion.version == 1,
                )
            )
        ).scalar_one()
        assert linked.meta["cover"] == f"media/{processed.skill_run_id}/cover.png"
    finally:
        _teardown(monkeypatch)


async def test_publish_job_cover_route_404_for_unknown_job(
    client, tmp_path, monkeypatch
):
    _setup(tmp_path, monkeypatch)
    try:
        resp = await client.post(
            f"/api/publish/jobs/{uuid.uuid4()}/cover",
            json={"style": "杂志简约", "ratio": "wechat_cover"},
        )
        assert resp.status_code == 404
    finally:
        _teardown(monkeypatch)


async def test_cover_route_with_link_content_id_persists_string(
    client, db_session, tmp_path, monkeypatch
):
    """路由带 link_content_id 时必须 202，且 payload 落库为 JSON 可序列化的字符串。"""
    _setup(tmp_path, monkeypatch)
    try:
        project_id = await _create_project(client, "封面关联")
        content_id = await _create_content(client, project_id, "储能指南")
        resp = await client.post(
            f"/api/projects/{project_id}/media/cover-image",
            json={
                "title": "储能指南",
                "style": "杂志简约",
                "ratio": "wechat_cover",
                "link_content_id": content_id,
            },
        )
        assert resp.status_code == 202, resp.text
        body = resp.json()
        job = (
            await db_session.execute(
                select(MediaJob).where(MediaJob.id == uuid.UUID(body["id"]))
            )
        ).scalar_one()
        raw_link = job.payload.get("link_content_id")
        assert isinstance(raw_link, str), repr(raw_link)
        assert raw_link == content_id
    finally:
        _teardown(monkeypatch)


async def test_cover_route_creates_wechat_platform_content(
    client, db_session, tmp_path, monkeypatch
):
    """cover-image 经路由创建的 Content 平台必须是 wechat，而非 douyin 默认。"""
    registry, storage, _ = _setup(tmp_path, monkeypatch)
    try:
        project_id = await _create_project(client, "封面平台")
        resp = await client.post(
            f"/api/projects/{project_id}/media/cover-image",
            json={"title": "储能指南", "style": "杂志简约", "ratio": "wechat_cover"},
        )
        assert resp.status_code == 202, resp.text
        processed = await run_media_job(
            session=db_session,
            job_id=resp.json()["id"],
            registry=registry,
            storage=storage,
        )
        assert processed.status == "succeeded", processed.error_message
        image_content = (
            await db_session.execute(select(Content).where(Content.kind == "image"))
        ).scalar_one()
        assert image_content.platform == "wechat"
    finally:
        _teardown(monkeypatch)


async def test_publish_cover_route_truncates_long_content_title(
    client, tmp_path, monkeypatch
):
    """Content 标题最长 300 字，cover-image manifest title 上限 60，路由需截断。"""
    _setup(tmp_path, monkeypatch)
    try:
        project_id = await _create_project(client, "长标题封面")
        content_id = await _create_content(client, project_id, "超长标题" * 20)
        account = (
            await client.post(
                "/api/accounts",
                json={
                    "platform": "wechat",
                    "name": "长标题账号",
                    "credential": {"app_id": "wx-long", "app_secret": "long-secret"},
                },
            )
        ).json()
        job = (
            await client.post(
                "/api/publish/jobs",
                json={
                    "content_id": content_id,
                    "platform": "wechat",
                    "account_id": account["id"],
                },
            )
        ).json()
        resp = await client.post(
            f"/api/publish/jobs/{job['id']}/cover",
            json={"style": "杂志简约", "ratio": "wechat_cover"},
        )
        assert resp.status_code == 202, resp.text
        assert resp.json()["skill_id"] == "cover-image"
    finally:
        _teardown(monkeypatch)


async def test_cover_link_skips_cross_project_content(
    db_session, tmp_path, monkeypatch
):
    """cover 任务跨项目关联内容时不回链（同租户不同项目）。"""
    registry, storage, _ = _setup(tmp_path, monkeypatch)
    try:
        project_a = Project(tenant_id=DEFAULT_TENANT_ID, title="封面项目A")
        db_session.add(project_a)
        await db_session.flush()
        project_b = Project(tenant_id=DEFAULT_TENANT_ID, title="内容项目B")
        db_session.add(project_b)
        await db_session.flush()
        article = Content(
            tenant_id=DEFAULT_TENANT_ID,
            project_id=project_b.id,
            platform="wechat",
            kind="article",
            title="跨项目文章",
            current_version=1,
        )
        db_session.add(article)
        await db_session.flush()
        version = ContentVersion(
            tenant_id=DEFAULT_TENANT_ID,
            content_id=article.id,
            version=1,
            title="跨项目文章",
            body="正文",
            source="manual",
        )
        db_session.add(version)
        await db_session.commit()

        job = await create_media_job(
            session=db_session,
            registry=registry,
            tenant_id=DEFAULT_TENANT_ID,
            project=project_a,
            skill_id="cover-image",
            payload={
                "title": "跨项目文章",
                "style": "杂志简约",
                "ratio": "wechat_cover",
                "link_content_id": str(article.id),
            },
        )
        processed = await run_media_job(
            session=db_session,
            job_id=job.id,
            registry=registry,
            storage=storage,
        )
        assert processed.status == "succeeded", processed.error_message
        await db_session.refresh(version)
        assert "cover" not in (version.meta or {})
    finally:
        _teardown(monkeypatch)
