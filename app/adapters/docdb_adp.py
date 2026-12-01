from collections.abc import Callable, Iterable, MutableMapping, Sequence
from typing import Any, Literal, TypeVar

from pydantic import BaseModel, ValidationError
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from app.config import settings

_T = TypeVar("_T", bound=BaseModel)

type _UpdateOperator = Literal["set", "unset", "inc", "push", "pull"]


def _translate_id(filters: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    if "id" in filters:
        filters["_id"] = filters.pop("id")
    return filters


def _collection_name(collection: type[BaseModel]) -> str:
    return getattr(collection, "__collection_name__", collection.__name__)


class DocDBAdapterClass:
    def __init__(self) -> None:
        self._client: AsyncMongoClient[Any] = AsyncMongoClient(
            settings.mongodb_url, uuidRepresentation="standard"
        )
        self._db: AsyncDatabase[Any] | None = None

    async def initialize(self, db_name: str | None = None) -> None:
        """Connect to the configured database, or to the one named."""
        await self._client.aconnect()
        self._db = self._client.get_database(db_name or settings.mongodb_db_name)

    async def close(self) -> None:
        await self._client.aclose()

    @property
    def db(self) -> AsyncDatabase[Any]:
        if self._db is None:
            raise RuntimeError("DocDB not initialized")
        return self._db

    async def get(self, collection: type[_T], *, filters: MutableMapping[str, Any]) -> _T | None:
        doc = await self.db.get_collection(_collection_name(collection)).find_one(
            _translate_id(filters)
        )
        if doc is None:
            return None
        return collection.model_validate(doc)

    async def get_many(
        self,
        collection: type[_T],
        *,
        filters: MutableMapping[str, Any],
        sort: Iterable[tuple[str, Literal[-1, 1]]] | None = None,
        limit: int | None = None,
        unreadable: Callable[[Any, ValidationError], None] | None = None,
    ) -> list[_T]:
        """The documents that match, each read by its model.

        One its model cannot read raises, unless `unreadable` is given: it is then left
        out, and `unreadable` is handed its `_id` and why.
        """
        cursor = self.db.get_collection(_collection_name(collection)).find(_translate_id(filters))
        if sort:
            cursor = cursor.sort([("_id" if f == "id" else f, d) for f, d in sort])
        if limit is not None and limit > 0:
            cursor = cursor.limit(limit)
        docs = await cursor.to_list(length=None)
        if unreadable is not None:
            read: list[_T] = []
            for doc in docs:
                try:
                    read.append(collection.model_validate(doc))
                except ValidationError as err:
                    unreadable(doc.get("_id"), err)
            return read
        return [collection.model_validate(doc) for doc in docs]

    async def documents(
        self,
        collection: type[BaseModel],
        *,
        filters: MutableMapping[str, Any],
        sort: Iterable[tuple[str, Literal[-1, 1]]] | None = None,
    ) -> list[dict[str, Any]]:
        """Documents exactly as they are stored, not read by their model: to copy them whole."""
        cursor = self.db.get_collection(_collection_name(collection)).find(_translate_id(filters))
        if sort:
            cursor = cursor.sort([("_id" if f == "id" else f, d) for f, d in sort])
        return await cursor.to_list(length=None)

    async def insert_documents(
        self, collection: type[BaseModel], documents: Sequence[MutableMapping[str, Any]]
    ) -> None:
        """Insert documents exactly as given, in order, in one request."""
        if documents:
            await self.db.get_collection(_collection_name(collection)).insert_many(documents)

    async def insert(self, data: _T) -> _T:
        await self.db.get_collection(_collection_name(data.__class__)).insert_one(
            data.model_dump(by_alias=True)
        )
        return data

    async def insert_many(self, data: Sequence[_T]) -> list[_T]:
        """Insert documents of one collection, in order, in one request."""
        if data:
            await self.db.get_collection(_collection_name(data[0].__class__)).insert_many(
                [item.model_dump(by_alias=True) for item in data]
            )
        return list(data)

    async def update(
        self,
        collection: type[_T],
        filters: MutableMapping[str, Any],
        update_data: MutableMapping[str, Any],
        operator: _UpdateOperator = "set",
        *,
        upsert: bool = False,
    ) -> int:
        result = await self.db.get_collection(_collection_name(collection)).update_one(
            _translate_id(filters), {f"${operator}": update_data}, upsert=upsert
        )
        # An upsert that inserts matches nothing; count it as one affected document
        # so callers can keep treating 0 as "not found".
        return result.matched_count or (1 if result.upserted_id is not None else 0)

    async def delete(self, collection: type[_T], filters: MutableMapping[str, Any]) -> int:
        """Delete the first document that matches. Returns 1, or 0 when none did."""
        result = await self.db.get_collection(_collection_name(collection)).delete_one(
            _translate_id(filters)
        )
        return result.deleted_count

    async def delete_many(self, collection: type[_T], filters: MutableMapping[str, Any]) -> int:
        result = await self.db.get_collection(_collection_name(collection)).delete_many(
            _translate_id(filters)
        )
        return result.deleted_count

    async def count(self, collection: type[_T], *, filters: MutableMapping[str, Any]) -> int:
        return await self.db.get_collection(_collection_name(collection)).count_documents(
            _translate_id(filters)
        )

    async def create_index(
        self,
        collection: type[_T],
        keys: list[tuple[str, Literal[-1, 1]]],
        *,
        unique: bool = False,
        name: str | None = None,
        only: MutableMapping[str, Any] | None = None,
    ) -> str:
        """Create an index. `only` limits it to the documents that match that filter."""
        options: dict[str, Any] = {"unique": unique, "name": name}
        if only is not None:
            options["partialFilterExpression"] = only
        return await self.db.get_collection(_collection_name(collection)).create_index(
            keys, **options
        )
