"""Mongo identifiers can be ObjectId (new records) or string IDs (Travel Mini seed data)."""
from bson import ObjectId


def id_variants(value):
    value = str(value)
    values = [value]
    if ObjectId.is_valid(value):
        parsed = ObjectId(value)
        if parsed not in values:
            values.append(parsed)
    return values


def id_query(value):
    return {"_id": {"$in": id_variants(value)}}


def find_by_id(collection, value, projection=None):
    return collection.find_one(id_query(value), projection)
