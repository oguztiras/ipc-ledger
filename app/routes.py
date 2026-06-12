"""HTTP routes.

Still one blueprint -- it splits per-resource when certificates arrive in
Stage 5. Write paths follow post/redirect/get: a successful POST never
renders a page, it redirects to one, so refreshing can't double-submit.
"""
from flask import (
    Blueprint, Response, flash, redirect, render_template, request, url_for,
)

from .boq_import import RowProblem, parse_boq_file
from .extensions import db
from .forms import parse_project_form
from .models import BoQItem, Project

bp = Blueprint("main", __name__)


@bp.get("/")
def index():
    projects = db.session.scalars(
        db.select(Project).order_by(Project.created_at.desc())
    ).all()
    return render_template("index.html", projects=projects)


@bp.get("/projects/new")
def new_project():
    return render_template(
        "project_form.html", values={"retention_pct": "10.00"}, errors={}
    )


@bp.post("/projects/new")
def create_project():
    data, errors = parse_project_form(request.form)
    if errors:
        return (
            render_template("project_form.html", values=request.form, errors=errors),
            400,
        )

    project = Project(**data)
    db.session.add(project)
    db.session.commit()
    flash(f"Project \u201c{project.name}\u201d created.", "success")
    return redirect(url_for("main.project_detail", project_id=project.id))


@bp.get("/projects/<int:project_id>")
def project_detail(project_id: int):
    project = db.get_or_404(Project, project_id)
    return render_template("project_detail.html", project=project)


# ---- BoQ import (Stage 3) -------------------------------------------------


@bp.get("/projects/<int:project_id>/boq/import")
def boq_import_form(project_id: int):
    project = db.get_or_404(Project, project_id)
    if project.boq_locked:
        flash("The bill is locked: certificates already exist against it.", "error")
        return redirect(url_for("main.project_detail", project_id=project.id))
    return render_template("boq_import.html", project=project, problems=[])


@bp.post("/projects/<int:project_id>/boq/import")
def boq_import(project_id: int):
    project = db.get_or_404(Project, project_id)
    if project.boq_locked:
        flash("The bill is locked: certificates already exist against it.", "error")
        return redirect(url_for("main.project_detail", project_id=project.id))

    file = request.files.get("boq_file")
    if file is None or file.filename == "":
        problems = [RowProblem(None, "Choose a file to upload.")]
        return render_template(
            "boq_import.html", project=project, problems=problems
        ), 400

    result = parse_boq_file(file.read(), file.filename)
    if not result.ok:
        # All-or-nothing: report everything, import nothing.
        return render_template(
            "boq_import.html", project=project, problems=result.problems
        ), 400

    # Replace atomically: the clear() and the inserts share ONE commit, so
    # there is no moment where the project has half a bill.
    project.boq_items.clear()
    for row in result.rows:
        project.boq_items.append(BoQItem(
            item_code=row.item_code,
            description=row.description,
            unit=row.unit,
            contract_qty=row.contract_qty,
            unit_rate=row.unit_rate,
            sort_order=row.sort_order,
        ))
    db.session.commit()

    message = f"Imported {len(result.rows)} bill items."
    if result.blank_rows:
        message += f" ({result.blank_rows} blank row(s) skipped.)"
    flash(message, "success")
    return redirect(url_for("main.project_detail", project_id=project.id))


@bp.get("/boq-template.csv")
def boq_template():
    """A downloadable sample so nobody has to guess the layout."""
    sample = (
        "item_code,description,unit,contract_qty,unit_rate\r\n"
        "A.01,Excavation in all soils not exceeding 1.5m deep,m3,1200,18.50\r\n"
        "A.02,Blinding concrete 75mm thick,m2,450.5,32.00\r\n"
        "B.01,Reinforced concrete C40 in foundations,m3,890.250,615.75\r\n"
    )
    return Response(
        sample,
        mimetype="text/csv",
        headers={"Content-Disposition": 'attachment; filename="boq_template.csv"'},
    )
