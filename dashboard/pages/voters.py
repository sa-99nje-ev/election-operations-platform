from dash import html
import dash_bootstrap_components as dbc
from dashboard.components import kpi_card


def layout():
    return html.Div([
        html.H2("Aggregate voter statistics", className="text-light mb-4"),
        html.P("No individual voter records or national identifiers are accessible here."),
        dbc.Row([
            dbc.Col(kpi_card("Active", "voter-active", "fa fa-user-check"), width=4),
            dbc.Col(kpi_card("Inactive", "voter-inactive", "fa fa-user-slash"), width=4),
            dbc.Col(kpi_card("Suspended", "voter-suspended", "fa fa-user-lock"), width=4),
        ]),
        html.Div(id="voter-table-container"),
    ])
