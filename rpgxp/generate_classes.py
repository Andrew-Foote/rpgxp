from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from enum import Enum
import functools as ft
import itertools as it
import operator
from typing import assert_never, Self, Sequence

import more_itertools as mit

from rpgxp import settings
from rpgxp.schema import Schema as s, rpgxp_schema
from rpgxp.util import OrderedSet, ordered_set


class ImportType(Enum):
	BUILTIN = 0
	THIRDPARTY = 1
	LOCAL = 2

@ft.total_ordering
@dataclass(frozen=True)
class Import:
	content: str
	type: ImportType

	def __str__(self) -> str:
		return self.content

	def sort_key(self) -> tuple[int, str]:
		return (self.type.value, self.content)

	def __lt__(self: Self, other: Self) -> bool:
		return self.sort_key() < other.sort_key()

@dataclass(frozen=True)
class TypeAnn:
	type: str
	required_imports: set[Import]=field(default_factory=set)

class ClassMemberBase(ABC):
	@property
	@abstractmethod
	def required_imports(self) -> set[Import]:
		...

@dataclass(frozen=True)
class AttrDecl(ClassMemberBase):
	name: str
	type_ann: TypeAnn

	def __str__(self) -> str:
		return f'{self.name}: {self.type_ann.type}'
	
	@property
	def required_imports(self) -> set[Import]:
		return self.type_ann.required_imports

@dataclass(frozen=True)
class VarAssignment(ClassMemberBase):
	name: str
	value: str
	value_required_imports: set[Import]=field(default_factory=set)

	def __str__(self) -> str:
		return f'{self.name} = {self.value}'
	
	@property
	def required_imports(self) -> set[Import]:
		return self.value_required_imports

ClassMember = AttrDecl | VarAssignment

@dataclass(frozen=True)
class ClassDecl:
	name: str
	members: list[ClassMember]=field(default_factory=list)
	bases: list[str]=field(default_factory=list)
	bases_required_imports: set[Import]=field(default_factory=set)

	def __str__(self) -> str:
		bases_csv = ', '.join(self.bases)
		bases_string = f'({bases_csv})' if self.bases else ''

		return '\n'.join([
			'@dataclass(frozen=True)',
			f'class {self.name}{bases_string}:',
			*(f'    {decl}' for decl in self.members),
		])
	
	@property
	def required_imports(self) -> set[Import]:
		return set().union(
			{Import('from dataclasses import dataclass', ImportType.BUILTIN)},
			self.bases_required_imports,
			*(member.required_imports for member in self.members)
		)

@dataclass(frozen=True)
class Module:
	class_decls: list[ClassDecl] = field(default_factory=list)
	
	@property
	def required_imports(self) -> set[Import]:
		return set().union(*(
			class_decl.required_imports for class_decl in self.class_decls
		))

	def __str__(self) -> str:
		return '\n'.join([
			*(str(imp) for imp in sorted(self.required_imports)),
			'',
			'\n\n'.join(map(str, self.class_decls))
		])


def obj_subschemas(schema: s.Schema) -> Iterator[s.ObjSchema]:
	match schema:
		case (
			s.BoolSchema() | s.IntBoolSchema() | s.IntSchema()
			| s.FloatSchema() | s.StrSchema() | s.ZlibSchema()
			| s.NDArraySchema() | s.EnumSchema() | s.MaterialRefSchema() 
			| s.FKSchema()
		):
			pass
		case s.ObjSchema():
			yield schema

			for field in schema.fields:
				yield from obj_subschemas(field.schema)

			if isinstance(schema, s.RPGVariantObjSchema):
				for variant in schema.variants:
					yield from variant_obj_subschemas(variant)
		case s.ListSchema() | s.SetSchema():
			yield from obj_subschemas(schema.item_schema)
		case s.DictSchema():
			yield from obj_subschemas(schema.key_schema)
			yield from obj_subschemas(schema.value_schema)
		case s.SingleFileSchema(content_schema):
			yield from obj_subschemas(schema.content_schema)
		case s.MultipleFilesSchema():
			yield from obj_subschemas(schema.content_schema)
		case _:
			assert_never(schema)

def variant_obj_subschemas(variant: s.Variant) -> Iterator[s.ObjSchema]:
	match variant:
		case s.SimpleVariant():
			for field in variant.fields:
				yield from obj_subschemas(field.schema)
		case s.ComplexVariant():
			for subvariant in variant.variants:
				yield from variant_obj_subschemas(subvariant)
		case _:
			assert_never(variant)

def type_ann_from_schema(schema: s.DataSchema) -> TypeAnn:
	match schema:
		case s.BoolSchema() | s.IntBoolSchema():
			return TypeAnn('bool')
		case s.IntSchema():
			return TypeAnn('int')
		case s.FloatSchema():
			return TypeAnn('float')
		case s.StrSchema() | s.ZlibSchema() | s.MaterialRefSchema():
			return TypeAnn('str')
		case s.NDArraySchema():
			return TypeAnn(
				'np.ndarray',
				{Import('import numpy as np', ImportType.THIRDPARTY)}
			)
		case s.EnumSchema(enum_class):
			class_name = enum_class.__name__

			return TypeAnn(class_name, {Import(
				f'from rpgxp.common import {class_name}', ImportType.LOCAL
			)})
		case s.FKSchema(foreign_schema_thunk, nullable):
			result = type_ann_from_schema(foreign_schema_thunk().pk_schema())

			if nullable:
				result = TypeAnn(
					f'{result.type} | None',
					result.required_imports
				)

			return result
		case s.ObjSchema():
			return TypeAnn(schema.class_name)
		case s.ListSchema():
			result = type_ann_from_schema(schema.item_schema)
			return TypeAnn(f'list[{result.type}]', result.required_imports)
		case s.SetSchema():
			result = type_ann_from_schema(schema.item_schema)
			return TypeAnn(f'set[{result.type}]', result.required_imports)
		case s.DictSchema():
			key_ann = type_ann_from_schema(schema.key_schema)
			value_ann = type_ann_from_schema(schema.value_schema)

			return TypeAnn(
				f'dict[{key_ann.type}, {value_ann.type}]',
				key_ann.required_imports | value_ann.required_imports
			)
		case s.SingleFileSchema(_, content_schema):
			return type_ann_from_schema(content_schema)
		case s.MultipleFilesSchema(_, _, keys, content_schema):
			key_type = f'tuple{", ".join("str" for _ in keys)}'
			value_ann = type_ann_from_schema(content_schema)
			
			return TypeAnn(
				f'dict[{key_type}, {value_ann.type}]',
				value_ann.required_imports
			)
		case _:
			assert_never(schema)

def class_decls_from_obj_schema(obj_schema: s.ObjSchema) -> Iterator[ClassDecl]:
	if isinstance(obj_schema, s.RPGVariantObjSchema):
		fields = [field.as_field() for field in obj_schema.fields]

		yield from class_decls_from_variant_schema(
			obj_schema.class_name, fields,
			obj_schema.discriminant_name, obj_schema.variants
		)
	else:
		yield ClassDecl(
			obj_schema.class_name,
			[
				AttrDecl(field.name, type_ann_from_schema(field.schema))
				for field in obj_schema.fields
			]
		)

def class_decls_from_variant_schema(
	class_name: str,
	fields: list[s.Field],
	discriminant_name: str,
	variants: Iterable[s.Variant],
	var_assignments: list[ClassMember] | None=None,
	parent_name: str | None=None
) -> Iterator[ClassDecl]:

	if var_assignments is None:
		var_assignments = []

	class_members = [*var_assignments]

	for field in fields:
		field_name = field.name
		field_ann = type_ann_from_schema(field.schema)

		if field_name == discriminant_name:
			field_ann = TypeAnn(
				f'ClassVar[{field_ann.type}]',
				field_ann.required_imports | {Import(
					'from typing import ClassVar', ImportType.BUILTIN
				)}
			)

		class_members.append(AttrDecl(field_name, field_ann))

	bases = ([] if parent_name is None else [parent_name]) + ['ABC']
	bases_required_imports = {Import('from abc import ABC', ImportType.BUILTIN)}

	yield ClassDecl(class_name, class_members, bases, bases_required_imports)

	for variant in variants:
		subclass_name = f'{class_name}_{variant.name}'

		new_var_assignments = [
			*var_assignments,
			VarAssignment(discriminant_name, variant.discriminant_value)
		]

		match variant:
			case s.SimpleVariant(_, _, fields):
				class_members = [*new_var_assignments]

				for field in fields:
					field_ann = type_ann_from_schema(field.schema)
					class_members.append(AttrDecl(field.name, field_ann))

				yield ClassDecl(subclass_name, class_members, [class_name])
			case s.ComplexVariant(
				_, _, subfields, subdiscriminant_name, subvariants
			):
				yield from class_decls_from_variant_schema(
					subclass_name, subfields, subdiscriminant_name,
					subvariants, new_var_assignments, class_name
				)
			case _:
				assert_never(variant)

def generate_module() -> Module:
	obj_schemas = mit.unique_everseen(it.chain.from_iterable(
		obj_subschemas(file_schema) for file_schema in rpgxp_schema.FILES
	), key=lambda obj_schema: obj_schema.class_name)

	return Module(list(it.chain.from_iterable(
		class_decls_from_obj_schema(obj_schema) for obj_schema in obj_schemas
	)))

def run() -> None:
	module = generate_module()
	module_path = settings.package_root / 'generated/schema.py'

	with module_path.open('w') as module_file:
		module_file.write(str(module))

if __name__ == '__main__':
	run()
