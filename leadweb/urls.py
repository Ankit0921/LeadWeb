"""URL routes. Every view requires login by default (LoginRequiredMiddleware in settings);
only the login page and the first-account page are public (see accounts.login, accounts.first_user)."""

from django.contrib.auth.views import LogoutView
from django.urls import path

from leads import board, clocks, dashboard, excel, followups, labels, locks, phones, presence, record, views, views_home, walk
from leads import views_accounts as accounts
from leadweb.security import rate_limit

urlpatterns = [
    path("", views_home.home, name="home"),
    path("types/<int:pk>/", views.leads, name="leads"),
    path("types/<int:pk>/setup/", views.setup, name="setup"),
    path("types/<int:pk>/leads/new/", record.lead_add, name="lead_add"),
    path("types/<int:pk>/leads/<int:lead_pk>/", record.lead, name="lead"),
    path("types/<int:pk>/leads/<int:lead_pk>/edit/", record.lead_edit, name="lead_edit"),
    path("types/<int:pk>/leads/<int:lead_pk>/here/", presence.here, name="here"),  # "on it": the open page's beat
    path("types/<int:pk>/leads/<int:lead_pk>/take/", record.lead_take, name="lead_take"),
    path("types/<int:pk>/leads/<int:lead_pk>/next/", walk.lead_next, name="lead_next"),
    path("types/<int:pk>/live/", presence.live, name="live"),  # labels and "on it" of an open table or board
    path("types/<int:pk>/leads/<int:lead_pk>/follow-ups/<int:fu_pk>/done/", followups.followup_done, name="followup_done"),
    path("types/<int:pk>/leads/<int:lead_pk>/follow-ups/<int:fu_pk>/remove/", followups.followup_remove, name="followup_remove"),
    path("follow-ups/", followups.followups, name="followups"),
    path("dashboard/", dashboard.dashboard, name="dashboard"),
    path("search/", dashboard.search, name="search"),
    path("types/<int:pk>/board/", board.board, name="board"),
    path("types/<int:pk>/board/move/", board.board_move, name="board_move"),
    path("types/<int:pk>/import/", views.import_file, name="import"),  # name is used by UploadGateMiddleware
    path("import/", views_home.import_named, name="import_named"),  # name is used by UploadGateMiddleware
    path("types/<int:pk>/allocate/", views.allocate, name="allocate"),
    path("types/<int:pk>/copy/", views.copy_rows, name="copy"),
    path("types/<int:pk>/download/", views.download, name="download"),
    path("types/<int:pk>/excel/", excel.export, name="excel"),
    path("types/<int:pk>/lock/", locks.lock, name="lock"),
    path("types/<int:pk>/unlock/", locks.unlock, name="unlock"),
    path("types/<int:pk>/files/<int:sheet_pk>/lock/", locks.file_lock, name="file_lock"),  # one file: lock or unlock
    path("types/<int:pk>/delete/", views_home.type_delete, name="type_delete"),
    path("pins/<int:pk>/remove/", views_home.pin_remove, name="pin_remove"),
    path("types/<int:pk>/regions/", views.region_add, name="region_add"),
    path("types/<int:pk>/phone/", phones.phone_column, name="phone_column"),
    path("types/<int:pk>/regions/<int:region_pk>/delete/", views.region_delete, name="region_delete"),
    path("users/", accounts.users, name="users"),
    path("users/<int:pk>/active/", accounts.user_active, name="user_active"),
    path("users/<int:pk>/password/", accounts.user_password, name="user_password"),
    path("labels/", labels.labels, name="labels"),
    path("labels/<int:pk>/", labels.label_change, name="label_change"),
    path("labels/<int:pk>/remove/", labels.label_remove, name="label_remove"),
    path("activity/", accounts.activity, name="activity"),
    path("clocks/", clocks.choose, name="clocks"),
    path("accounts/login/", accounts.login, name="login"),
    path("accounts/first/", accounts.first_user, name="first_user"),
    path("accounts/logout/", LogoutView.as_view(), name="logout"),  # name is used by security.LoginRequired
    path("accounts/password/", rate_limit("password", 10, 3600)(accounts.PasswordChange.as_view()), name="password"),
]
