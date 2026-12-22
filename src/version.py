"""Centralized product, engine, schema, and build-identity constants for ExcelLens 3.4."""

PRODUCT_NAME = "ExcelLens"
PRODUCT_VERSION = "4.0.4"
ENGINE_VERSION = "4.0.4"
REPORT_SCHEMA_VERSION = 2
PLAN_SCHEMA_VERSION = 2
CONTRACT_SCHEMA_VERSION = 1
MAPPING_SCHEMA_VERSION = 1
BUILD_IDENTITY = "v4.0.4-offline-win64"
VERIFIED_PYTHON_MATRIX = ("3.13-win_amd64", "3.15-win_amd64")


def version_info() -> dict[str, object]:
    """Return a structured, portable version and build identity dictionary."""
    return {
        "product": PRODUCT_NAME,
        "product_version": PRODUCT_VERSION,
        "engine_version": ENGINE_VERSION,
        "report_schema_version": REPORT_SCHEMA_VERSION,
        "plan_schema_version": PLAN_SCHEMA_VERSION,
        "contract_schema_version": CONTRACT_SCHEMA_VERSION,
        "mapping_schema_version": MAPPING_SCHEMA_VERSION,
        "build_identity": BUILD_IDENTITY,
        "verified_python_matrix": list(VERIFIED_PYTHON_MATRIX),
    }
