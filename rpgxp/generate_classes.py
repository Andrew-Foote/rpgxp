from dataclasses import dataclass, field
import itertools as it
from typing import assert_never, Iterable, Iterator, Self, Sequence

import more_itertools as mit

from rpgxp import settings
from rpgxp.schema import Schema as s, rpgxp_schema

@dataclass
class AttrDecl:
	name: str
	type_: str

	def __str__(self) -> str:
		return f'{self.name}: {self.type_}'

@dataclass
class VarAssignment:
	name: str
	value: str

	def __str__(self) -> str:
		return f'{self.name} = {self.value}'

ClassMember = AttrDecl | VarAssignment

@dataclass
class ClassDecl:
	name: str
	members: Sequence[ClassMember]=field(default_factory=lambda: [])
	bases: Sequence[str]=field(default_factory=lambda: [])

	def __str__(self) -> str:
		bases_csv = ', '.join(self.bases)
		bases_string = f'({bases_csv})' if self.bases else ''

		return '\n'.join([
			'@dataclass(frozen=True)',
			f'class {self.name}{bases_string}:',
			*(f'    {decl}' for decl in self.members),
		])

@dataclass
class Module:
	members: list[ClassDecl] = field(default_factory=lambda: [])

	def __str__(self) -> str:
		return '\n'.join([
			'from abc import ABC',
			'from dataclasses import dataclass',
			'from typing import ClassVar, Optional',
			'import numpy as np',
			'from rpgxp.common import *',
			'',
			'\n\n'.join(map(str, self.members)),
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

def schema_to_type(schema: s.DataSchema) -> str:
	match schema:
		case s.BoolSchema() | s.IntBoolSchema():
			return 'bool'
		case s.IntSchema():
			return 'int'
		case s.FloatSchema():
			return 'float'
		case s.StrSchema() | s.ZlibSchema() | s.MaterialRefSchema():
			return 'str'
		case s.NDArraySchema():
			return 'np.ndarray'
		case s.EnumSchema(enum_class):
			return enum_class.__name__
		case s.FKSchema(foreign_schema_thunk, nullable):
			result = schema_to_type(foreign_schema_thunk().pk_schema())

			if nullable:
				result = f'Optional[{result}]'

			return result
		case s.ObjSchema():
			return schema.class_name
		case s.ListSchema():
			return f'list[{schema_to_type(schema.item_schema)}]'
		case s.SetSchema():
			return f'set[{schema_to_type(schema.item_schema)}]'
		case s.DictSchema():
			key_type = schema_to_type(schema.key_schema)
			value_type = schema_to_type(schema.value_schema)
			return f'dict[{key_type}, {value_type}]'
		case s.SingleFileSchema(_, content_schema):
			return schema_to_type(content_schema)
		case s.MultipleFilesSchema(_, _, keys, content_schema):
			key_type_args = ', '.join('str' for _ in keys)
			key_type = f'tuple[{key_type_args}]'
			value_type = schema_to_type(content_schema)
			return f'dict[{key_type}, {value_type}]'
		case _:
			assert_never(schema)

def class_decls_from_obj_schema(obj_schema: s.ObjSchema) -> Iterator[ClassDecl]:
	if isinstance(obj_schema, s.RPGVariantObjSchema):
		fields = [
			s.Field(field.name, field.schema)
			for field in obj_schema.fields
		]

		yield from class_decls_from_variant_schema(
			obj_schema.class_name, fields,
			obj_schema.discriminant_name, obj_schema.variants
		)
	else:
		members = []

		for field in obj_schema.fields:
			type_ = schema_to_type(field.schema)
			members.append(AttrDecl(field.name, type_))

		yield ClassDecl(obj_schema.class_name, members)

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
		field_type = schema_to_type(field.schema)

		if field.name == discriminant_name:
			field_type = f'ClassVar[{field_type}]'

		class_members.append(AttrDecl(field.name, field_type))

	bases = ['ABC']

	if parent_name is not None:
		bases.insert(0, parent_name)

	yield ClassDecl(class_name, class_members, bases)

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
					type_ = schema_to_type(field.schema)
					class_members.append(AttrDecl(field.name, type_))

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
