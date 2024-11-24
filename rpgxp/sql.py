from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, assert_never, Iterator, Self
import more_itertools as mit
import apsw

class SQLType(Enum):
	NULL = 'NULL'
	INTEGER = 'INTEGER'
	REAL = 'REAL'
	TEXT = 'TEXT'
	BLOB = 'BLOB'

def python_type_to_sql(t: type) -> SQLType:
	if issubclass(t, type(None)):
		return SQLType.NULL
	elif issubclass(t, int):
		return SQLType.INTEGER
	elif issubclass(t, float):
		return SQLType.REAL
	elif issubclass(t, bytes):
		return SQLType.BLOB
	elif issubclass(t, str):
		return SQLType.TEXT
	else:
		raise ValueError(f'cannot convert Python type {t} to SQL')

def format_value(value: apsw.SQLiteValue) -> str:
	match value:
		case None:
			return 'NULL'
		case int() | float():
			return str(value)
		case bytes():
			return 'x' + ''.join(hex(byte)[2:].zfill(2) for byte in value)
		case str():
			return "'" + value.replace("'", "''") + "'"

def format_identifier(name: str) -> str:
	if name.upper() in apsw.keywords:
		name = f'"{name}"'

	return name

@dataclass
class ColumnSchema:
	name: str
	type_: SQLType
	nullable: bool=False
	default: str=''
	collate: str=''
	pk: bool=False
	generated_as: str=''

	def __str__(self) -> str:		
		result = f'{format_identifier(self.name)} {self.type_.value}'

		if not self.nullable:
			result += ' NOT NULL'

		if self.default:
			result += f' DEFAULT {self.default}'

		if self.collate:
			result += f' COLLATE {self.collate}'

		if self.generated_as:
			result += f' GENERATED ALWAYS AS ({self.generated_as})'

		return result

@dataclass(frozen=True)
class PKConstraint:
	pass

@dataclass(frozen=True)
class UniqueConstraint:
	pass

@dataclass(frozen=True)
class CheckConstraint:
	expr: str
	
@dataclass(frozen=True)
class FKConstraint:
	referenced_table: str
	referenced_columns: list[str]

@dataclass(frozen=True)
class Constraint:
	columns: list[str]
	"""The columns that the constraint relates to. This is optional for CHECK
	constraints (since the syntax for CHECK constraints doesn't involve listing
	the affected columns), but still useful for determing where to place the
	constraint---if the constraint relates to a single column, it will be
	written as a column constraint on that column, rather than as a table
	constraint."""

	data: PKConstraint | UniqueConstraint | CheckConstraint | FKConstraint

	def __str__(self) -> str:
		cols = self.columns
		data = self.data

		match data:
			case PKConstraint():
				cols_csv = ', '.join(format_identifier(col) for col in cols)
				return f'PRIMARY KEY ({cols_csv})'
			case UniqueConstraint():
				cols_csv = ', '.join(format_identifier(col) for col in cols)
				return f'UNIQUE ({cols_csv})'
			case CheckConstraint(expr):
				return f'CHECK ({expr})'
			case FKConstraint(table, rcols):
				cols_csv = ', '.join(format_identifier(col) for col in cols)
				rcols_csv = ', '.join(format_identifier(col) for col in rcols)
				
				return (
					f'FOREIGN KEY ({cols_csv}) REFERENCES '
					f'{format_identifier(table)} ({rcols_csv})'
				)
			case _:
				assert_never(data)

	def inline_string(self) -> str:
		data = self.data

		match data:
			case PKConstraint():
				return 'PRIMARY KEY'
			case UniqueConstraint():
				return 'UNIQUE'
			case CheckConstraint(expr):
				return f'({expr})'
			case FKConstraint(table, rcols):
				rcols_csv = ', '.join(format_identifier(col) for col in rcols)
				return f'REFERENCES {format_identifier(table)} ({rcols_csv})' 
			case _:
				assert_never(data)

@dataclass
class TableSchema:
	name: str
	
	members: list[
		ColumnSchema | Constraint
	] = field(default_factory=lambda: [])
	
	singleton: bool=False

	def __str__(self) -> str:
		column_decls: dict[str, str] = {}
		constraint_decls: list[str] = []

		# sqlite forces us to put all constraints after all columns
		for member in self.members:
			match member:
				case ColumnSchema():
					column_decls[member.name] = str(member)
				case Constraint(cols):
					if len(cols) == 1:
						col, = cols
						column_decls[col] += f' {member.inline_string()}'
					else:
						constraint_decls.append(str(member))
				case _:
					assert_never(member)

		decls_csv = ',\n    '.join(
			list(column_decls.values()) + constraint_decls
		)

		name = format_identifier(self.name)

		return '\n'.join([
			f'DROP TABLE IF EXISTS "{name}";',
			f'CREATE TABLE "{name}" (',
		    f'    {decls_csv}',
		    ') STRICT;'
		])
		
		# one reason to not do WITHOUT ROWID here is that the foreign_key_check
		# pragma doesn't identify the rows that failed the check by any means
		# other than their rowids		

	def columns(self) -> Iterator[ColumnSchema]:
		for member in self.members:
			if isinstance(member, ColumnSchema):
				yield member

	def non_generated_columns(self) -> Iterator[ColumnSchema]:
		for column in self.columns():
			if not column.generated_as:
				yield column

	def only_columns(self) -> Self:
		return self.__class__(
			self.name,
			list(self.columns()),
			self.singleton
		)

	def constraints(self) -> Iterator[Constraint]:
		for member in self.members:
			if isinstance(member, Constraint):
				yield member

	def pk(self) -> list[ColumnSchema]:
		result = [
			m for m in self.members
			if isinstance(m, ColumnSchema) and m.pk
		]

		if not result:
			print(self.members)
			raise ValueError(f'table {self.name} has no PK')

		return result

	def make_all_pks(self) -> None:
		for member in self.members:
			if isinstance(member, ColumnSchema):
				member.pk = True

	def make_all_nullable(self) -> None:
		for member in self.members:
			if isinstance(member, ColumnSchema):
				member.nullable = True

	def set_pk(self, pk_col_names: set[str]) -> None:
		found_names = set()

		for member in self.members:
			if isinstance(member, ColumnSchema):
				if member.name in pk_col_names:
					member.pk = True
					found_names.add(member.name)
				else:
					member.pk = False

		if found_names != pk_col_names:
			raise ValueError(
				"can't set primary key to include "
				f"{', '.join(pk_col_names - found_names)} because these "
				"columns don't exist"
			)

	def __add__(self, other: Self) -> Self:
		if other.name != self.name:
			raise ValueError(
				'cannot concatenate table schemas with different names'
			)

		return self.__class__(
			self.name,
			self.members + other.members,
			self.singleton, # self will override other!
		)

	def __iadd__(self, other: Self) -> Self:
		combined = self + other
		self.members = combined.members
		return self

@dataclass
class InsertStatement:
	table_name: str
	columns: tuple[str, ...]
	rows: list[tuple]

	def __str__(self) -> str:
		columns_csv = ', '.join(format_identifier(col) for col in self.columns)

		formatted_rows = []

		for row in self.rows:
			cells_csv = ', '.join(format_value(v) for v in row)
			formatted_rows.append(f'({cells_csv})')

		rows_csv = ',\n    '.join(formatted_rows)

		return (
			f'INSERT INTO {format_identifier(self.table_name)} ({columns_csv})'
			f' VALUES\n    {rows_csv};'
		)

@dataclass
class DeleteStatement:
	table_name: str

	def __str__(self) -> str:
		return f'DELETE FROM {format_identifier(self.table_name)};'

Statement = TableSchema | InsertStatement | DeleteStatement

@dataclass
class Script:
	statements: list[Statement]=field(default_factory=list)

	def __str__(self) -> str:
		return '\n\n'.join(map(str, self.statements))

	def __add__(self, other: Self) -> Self:
		return self.__class__(self.statements + other.statements)

	def __iadd__(self, other: Self) -> Self:
		combined = self + other
		self.statements = combined.statements
		return self

	def with_truncation(self) -> Self:
		inserts = (s for s in self.statements if isinstance(s, InsertStatement))
		tables = mit.unique_everseen(s.table_name for s in inserts)
		deletes = (DeleteStatement(t) for t in tables)
		return self.__class__([*deletes, *self.statements])
 