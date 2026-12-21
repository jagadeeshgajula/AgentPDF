"""Input and result types shared by CLI validation and MCP JSON Schema."""

from typing import Annotated, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

from .limits import MAX_PAGES
from .workspace import Workspace

PageNumbers = Annotated[
    list[Annotated[int, Field(ge=1)]],
    Field(
        min_length=1,
        max_length=MAX_PAGES,
        description="1-based page numbers in the requested order.",
    ),
]
PathName = Annotated[
    str,
    Field(
        min_length=1,
        max_length=1024,
        description="Authorized workspace-relative path. Use a new name for output.",
    ),
]
Font = Literal[
    "Helvetica", "Helvetica-Bold", "Times-Roman", "Times-Bold", "Courier", "Courier-Bold"
]
FontId = Annotated[str, Field(pattern=r"^(workspace|system)-[a-f0-9]{64}$")]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Asset(Model):
    snapshot: int = Field(ge=1, le=512)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class Request(Model):
    result_type: ClassVar[type[Model]]
    read_only: ClassVar[bool] = False

    def run(self, workspace: Workspace) -> Model:
        raise NotImplementedError


class Saved(Model):
    output: str
    page_count: int
    bytes: int


class CreatedParts(Model):
    outputs: list[str]
    page_counts: list[int]


class Dimensions(Model):
    page: int
    width_pt: float
    height_pt: float
    rotation: int


class Inspection(Model):
    page_count: int
    pages: list[Dimensions]
    metadata: dict[str, str]
    metadata_truncated: bool
    untrusted_content: Literal[True] = True


class WarningMessage(Model):
    code: str
    message: str


class ExtractedPage(Model):
    page: int
    text: str
    warnings: list[WarningMessage]


class Extraction(Model):
    pages: list[ExtractedPage]
    untrusted_content: Literal[True] = True


class Preview(Model):
    path: str
    bytes: int
    preview_only: Literal[True]
    moved: Literal[False]


class TrashPreview(Request):
    """Preview a regular workspace file's size and path. Never move it."""

    result_type = Preview
    read_only = True
    path: PathName

    def run(self, workspace: Workspace) -> Preview:
        return Preview(**workspace.preview(self.path))
