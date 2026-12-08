import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models.asset import Asset, AssetTag, BrandKit, ContentAssetRef
from app.models.project import Content, Project


async def test_asset_defaults_and_tags(db_session):
    asset = Asset(
        tenant_id="t1",
        kind="image",
        title="封面",
        filename="cover.png",
        mime="image/png",
        size=1234,
        checksum="a" * 64,
        storage_key="assets/t1/x.png",
    )
    db_session.add(asset)
    await db_session.flush()
    db_session.add(AssetTag(asset_id=asset.id, tag="封面"))
    await db_session.commit()
    assert asset.id is not None
    assert asset.source == "upload"
    assert asset.deleted_at is None
    tag = (
        await db_session.execute(
            select(AssetTag).where(AssetTag.asset_id == asset.id)
        )
    ).scalar_one()
    assert tag.tag == "封面"


async def test_brand_kit_unique_tenant_and_set_null_fk(db_session):
    asset = Asset(
        tenant_id="t1",
        kind="image",
        title="logo",
        filename="logo.png",
        mime="image/png",
        size=1,
        checksum="b" * 64,
        storage_key="assets/t1/x.png",
    )
    db_session.add(asset)
    await db_session.flush()
    kit = BrandKit(
        tenant_id="t1",
        logo_asset_id=asset.id,
        colors=[{"name": "主色", "hex": "#2563eb"}],
        fonts=[{"role": "title", "family": "Source Han Sans"}],
    )
    db_session.add(kit)
    await db_session.commit()
    assert kit.colors[0]["hex"] == "#2563eb"

    db_session.add(BrandKit(tenant_id="t1", colors=[], fonts=[]))
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()

    for column in (
        BrandKit.__table__.c.logo_asset_id,
        BrandKit.__table__.c.qr_asset_id,
    ):
        assert next(iter(column.foreign_keys)).ondelete == "SET NULL"


async def test_content_asset_ref_cascades_with_content(db_session):
    project = Project(tenant_id="t1", title="p")
    db_session.add(project)
    await db_session.flush()
    content = Content(tenant_id="t1", project_id=project.id, platform="wechat")
    db_session.add(content)
    await db_session.flush()
    asset = Asset(
        tenant_id="t1",
        kind="image",
        title="a",
        filename="a.png",
        mime="image/png",
        size=1,
        checksum="c" * 64,
        storage_key="assets/t1/x.png",
    )
    db_session.add(asset)
    await db_session.flush()
    db_session.add(
        ContentAssetRef(
            tenant_id="t1", content_id=content.id, asset_id=asset.id, version=1
        )
    )
    await db_session.commit()
    await db_session.delete(content)
    await db_session.commit()
    left = (
        await db_session.execute(
            ContentAssetRef.__table__.select().where(
                ContentAssetRef.content_id == content.id
            )
        )
    ).all()
    assert left == []
