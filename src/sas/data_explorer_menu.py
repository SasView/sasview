from dataclasses import dataclass
from typing import Literal

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMenu, QWidget

from sas.data_manager import NewDataManager
from sas.refactored import Perspective
from sas.stored_item import StoredItem


# TODO: Could we perhaps enforce that, if the action is send_to, the action_data
# should not be None?
@dataclass
class DataExplorerMenuAction:
    action: Literal["remove", "send_to", "view_data", "plot", "make_trend", "create_modifier"]
    action_data: Perspective | None = None


class DataExplorerMenu(QMenu):
    def __init__(self, parent: QWidget, data_manager: NewDataManager, selection: list[StoredItem], view_data: bool,
                 make_trend: bool, plot: bool, create_modifier: bool):
        super().__init__(parent)

        remove_action = QAction("Remove", parent)
        remove_action.setData(DataExplorerMenuAction("remove"))
        self.addAction(remove_action)

        if selection:
            send_to_menu = self.addMenu("Send To")

            for perspective in data_manager.items_of_type(Perspective):
                new_action = QAction(perspective.display_name, parent)
                new_action.setData(DataExplorerMenuAction("send_to", perspective))
                # Enabled as the Send button would be with this perspective as its target.
                new_action.setEnabled(perspective.can_accept(selection))
                send_to_menu.addAction(new_action)

        if view_data:
            view_data_action = QAction("View Data", parent)
            view_data_action.setData(DataExplorerMenuAction("view_data"))
            self.addAction(view_data_action)

        if make_trend:
            make_trend_action = QAction("Make Trend", parent)
            make_trend_action.setData(DataExplorerMenuAction("make_trend"))
            self.addAction(make_trend_action)

        if plot:
            plot_action = QAction("Plot", parent)
            plot_action.setData(DataExplorerMenuAction("plot"))
            self.addAction(plot_action)

        if create_modifier:
            modifier_action = QAction("Add a plot modifier", parent)
            modifier_action.setData(DataExplorerMenuAction("create_modifier"))
            self.addAction(modifier_action)
