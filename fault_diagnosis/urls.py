from django.urls import path
from . import views

urlpatterns = [
    path("input-contract/", views.input_contract, name="fault-diagnosis-input-contract"),
    path("status/", views.status, name="fault-diagnosis-status"),
    path("predict/", views.predict, name="fault-diagnosis-predict"),
    path("batch-predict/", views.batch_predict, name="fault-diagnosis-batch-predict"),
    path("simulate-inject/", views.simulate_inject, name="matlab-simulate-inject"),
]
