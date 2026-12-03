from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.models.product import Accompaniment, CakeDecoration, CakeFlavor, CakeSize
from app.schemas.admin import CatalogItem, Page


def catalog_page[CatalogT: (CakeSize, CakeFlavor, CakeDecoration, Accompaniment)](
    db: Session,
    model: type[CatalogT],
    page: int,
    page_size: int,
    *,
    active_only: bool = False,
) -> Page[CatalogItem]:
    filters = [model.active.is_(True)] if active_only else []
    total = db.scalar(select(func.count()).select_from(model).where(*filters)) or 0
    query = (
        select(model)
        .where(*filters)
        .order_by(model.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    if model is CakeSize:
        query = query.options(joinedload(CakeSize.price))
    elif model is CakeDecoration:
        query = query.options(joinedload(CakeDecoration.price))
    elif model is Accompaniment:
        query = query.options(joinedload(Accompaniment.price))
    items = db.scalars(query).all()
    return Page[CatalogItem](
        items=[CatalogItem.model_validate(item) for item in items],
        total=total,
        page=page,
        page_size=page_size,
    )
