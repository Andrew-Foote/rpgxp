from collections.abc import Generator, Iterable
from dataclasses import replace
from enum import Enum
from typing import assert_never
from rpgxp.schema import Schema as s
from rpgxp import db, settings, sql
from rpgxp.sql import SQLType
from rpgxp.util import camel_case_to_snake
from rpgxp.schema import rpgxp_schema

GenericStatement = sql.CreateTableSubstatement | sql.Statement

def organize_statements(
    statements: Iterable[GenericStatement]
) -> tuple[list[sql.CreateTableSubstatement], list[sql.Statement]]:
    
    inner: list[sql.CreateTableSubstatement] = []
    outer: list[sql.Statement] = []

    for statement in statements:
        match statement:
            case sql.CreateTableSubstatement():
                inner.append(statement)
            case sql.Statement():
                outer.append(statement)
            case _:
                assert_never(statement)
    
    return inner, outer

def statements_from_enum(cls: type[Enum]) -> Generator[sql.Statement]:
    name = camel_case_to_snake(cls.__name__)
    
    yield sql.TableSchema(name, [
        sql.ColumnSchema('id', SQLType.INTEGER),
        sql.PKConstraint(['id']),
        sql.ColumnSchema('name', SQLType.TEXT)
    ])

    yield sql.InsertStatement(name, ['id', 'name'], [
        (m.value, m.name) for m in cls
    ])

def statements_from_schema(
    schema: s.Schema, colname: str, table: str
) -> Generator[GenericStatement]:
    
    fcolname = sql.format_identifier(colname)

    match schema:
        case s.BoolSchema() | s.IntBoolSchema():
            yield sql.ColumnSchema(colname, SQLType.INTEGER, default='1')
            yield sql.CheckConstraint(f'{fcolname} IN (0, 1)')
        case s.IntSchema(lb, ub):
            yield sql.ColumnSchema(colname, SQLType.INTEGER)
            flb = sql.format_value(lb)
            fub = sql.format_value(ub)

            if lb is not None and ub is not None:
                yield sql.CheckConstraint(
                    f'{fcolname} BETWEEN {flb} AND {fub})'
                )
            elif lb is not None:
                yield sql.CheckConstraint(f'{fcolname} >= {flb}')
            elif ub is not None:
                yield sql.CheckConstraint(f'{fcolname} <= {fub}')
        case s.FloatSchema(lb, ub):
            yield sql.ColumnSchema(colname, SQLType.REAL)
            flb = sql.format_value(lb)
            fub = sql.format_value(ub)

            if lb is not None and ub is not None:
                yield sql.CheckConstraint(
                    f'{fcolname} BETWEEN {flb} AND {fub})'
                )
            elif lb is not None:
                yield sql.CheckConstraint(f'{fcolname} >= {flb}')
            elif ub is not None:
                yield sql.CheckConstraint(f'{fcolname} <= {fub}')
        case s.StrSchema() | s.ZlibSchema():
            yield sql.ColumnSchema(colname, SQLType.TEXT)
        case s.NDArraySchema():
            yield sql.ColumnSchema(colname, SQLType.BLOB)
        case s.EnumSchema(cls):
            coltype = sql.py_type_to_sql(cls.py_type)
            yield sql.ColumnSchema(colname, coltype)

            enum_table_name = camel_case_to_snake(cls.__name__)
            yield sql.FKConstraint([colname], enum_table_name, ['id'])

            yield sql.TableSchema(enum_table_name, [
                sql.ColumnSchema('id', SQLType.INTEGER),
                sql.PKConstraint(['id']),
                sql.ColumnSchema('name', SQLType.TEXT)
            ])

            yield sql.InsertStatement(enum_table_name, ['id', 'name'], [
                (m.value, m.name) for m in cls
            ])
        case s.MaterialRefSchema(type, subtype, nullable, enforce):
            type_colname = f'_{colname}__type'
            subtype_colname = f'_{colname}__subtype'
            yield sql.ColumnSchema(colname, SQLType.TEXT, nullable=nullable)
            yield sql.CheckConstraint(f"{fcolname} != ''")
            
            if enforce:
                yield sql.ColumnSchema(
                    type_colname, SQLType.TEXT,
                    generated_as=sql.format_value(type)
                )

                yield sql.ColumnSchema(
                    subtype_colname, SQLType.TEXT,
                    generated_as=sql.format_value(subtype)
                )

                yield sql.FKConstraint(
                    [colname, type_colname, subtype_colname],
                    'material',
                    ['name', 'type', 'subtype']
                )
        case s.FKSchema(foreign_schema_thunk, nullable):
            foreign_schema = foreign_schema_thunk()
            foreign_table_name = foreign_schema.table_name
            pk_db_name = foreign_schema.pk_db_name()
            pk_schema = foreign_schema.pk_schema()

            for statement in statements_from_schema(pk_schema, colname, table):
                if isinstance(statement, sql.ColumnSchema):
                    yield replace(statement, nullable=nullable)
        
            yield sql.FKConstraint([colname], foreign_table_name, [pk_db_name])
        case s.ObjSchema():
            for field in schema.fields:
                field_colname = f'{colname}_{field.db_name}'
                yield from statements_from_schema(field.schema, field_colname)

            if isinstance(schema, s.RPGVariantObjSchema):
                for variant in schema.variants:
                    yield from statements_from_variant(
                        variant, colname, table, table
                    )

                    # event_command_showtext

                    # let's say one of the fields for actors is a particular
                    # event command, fuck_command
                    # how would we model that in the db?
                    # we'd have 'event_command_indent' as a column on the 'actor'
                    # table fuck_command_indent
                    # and then we'd have a bunch of tables with names like
                    # 'actor_event_command_show_text'   actor_fuck_command_show_text
                    # with actor_id as the pk
        case s.ListSchema():
            
        case s.SingleFileSchema():
            assert colname == ''
            yield from statements_from_schema(schema.content_schema)
        case s.MultipleFilesSchema(_, table_name, keys, content_schema):
            assert colname == ''

            key_statements = [
                statements_from_schema(key.schema, key.db_name)
                for key in keys
            ]

            pk = [
                col.name for col in key_statements
                if isinstance(col, sql.ColumnSchema)
            ]

            statements = (
                key_statements
                + ([sql.PKConstraint(pk)] if pk else [])
                + list(statements_from_schema(content_schema, ''))
            ) 

            inner, outer = organize_statements(statements)
            yield sql.TableSchema(table_name, inner)
            yield from outer

def statements_from_variant(
    variant: s.Variant, colname: str, base_table: str, parent_table: str
) -> Generator[sql.Statement]:

    db_name = camel_case_to_snake(variant.db_name)
    table_name = f'{parent_table}_{colname}_{db_name}'

    # columns should be the PK cols of the parent table

    table = sql.TableSchema(table_name)

    for field in variant.fields:
        columns.extend()

def generate_schema() -> sql.Script:
    statements: list[sql.Statement] = []

    for file_schema in rpgxp_schema.FILES:
        statements.extend(statements_from_file_schema(file_schema))

    return statements

def run() -> None:
    schema = generate_schema()
    schema_path = settings.project_root / 'sql/schema.sql'

    with schema_path.open('w') as schema_file:
        schema_file.write(str(schema))

    connection = db.connect()
    connection.pragma('foreign_keys', False)

    with connection:
        connection.execute(schema)

if __name__ == '__main__':
    run()

