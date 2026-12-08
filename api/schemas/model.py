from pydantic import BaseModel, Field
from api.types import Base64, base64_examples
from api.image import png_mime_type


class ModelImageExample(BaseModel):
    label: str | None = Field(examples=["Cat"])
    latent: Base64 = Field(examples=[next(base64_examples)])
    style: Base64 = Field(examples=[next(base64_examples)])
    data: Base64 = Field(examples=[next(base64_examples)])


class Model(BaseModel):
    id: str = Field(min_length=1, examples=["animal"])
    name: str = Field(examples=["My Animal Model"])
    description: str
    conditional: bool = Field(examples=[True])
    labels: list[str] | None = Field(min_length=1, examples=[["Cat", "Dog", "Unicorn"]])
    maxStyles: int = Field(examples=[7])
    width: int = Field(ge=1, examples=[256])
    height: int = Field(ge=1, examples=[256])
    lossy: bool = Field(examples=[False])
    mimeType: str = Field(examples=[png_mime_type])
    samples: list[ModelImageExample] = Field(min_length=1)
