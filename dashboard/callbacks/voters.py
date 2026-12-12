from dash.dependencies import Input, Output
from dash import dash_table
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from dashboard.database import engine


def read_status_counts():
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT status, voter_count FROM public.dashboard_voter_counts ORDER BY status"))
        return [{"status": str(row.status), "count": int(row.voter_count)} for row in rows]


def register_voter_callbacks(app):
    @app.callback(
        [Output("voter-active", "children"), Output("voter-inactive", "children"),
         Output("voter-suspended", "children"), Output("voter-pending", "children"), Output("voter-table-container", "children")],
        [Input("global-interval", "n_intervals")],
    )
    def update_voters(n):
        try:
            records = read_status_counts()
        except SQLAlchemyError:
            return "Unavailable", "Unavailable", "Unavailable", "Unavailable", "Voter statistics unavailable."
        counts = {row["status"]: row["count"] for row in records}
        table = dash_table.DataTable(
            data=records,
            columns=[{"name": "Status", "id": "status"}, {"name": "Voter count", "id": "count"}],
            style_header={"backgroundColor": "#111827", "color": "white"},
            style_cell={"backgroundColor": "#1e293b", "color": "white"},
        )
        return (f"{counts.get('active', 0):,}", f"{counts.get('inactive', 0):,}",
                f"{counts.get('suspended', 0):,}", f"{counts.get('pending_activation', 0):,}", table)
