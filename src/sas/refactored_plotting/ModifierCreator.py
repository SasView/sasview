from PySide6.QtWidgets import QComboBox, QDialog, QFormLayout, QLabel, QPushButton

from sas.refactored_plotting.PlotKinds import PlotKind
from sas.refactored_plotting.PlotModifiers import (
    ModifierColormap,
    ModifierColourScale,
    ModifierLinecolor,
    ModifierLinestyle,
    PlotModifier,
)

MODIFIERS: dict[str, type[PlotModifier]] = {
    "Line Style": ModifierLinestyle,
    "Line Colour": ModifierLinecolor,
    "Colour Map": ModifierColormap,
    "Colour Scale": ModifierColourScale,
}


class ModifierCreator(QDialog):
    def __init__(self, kind: PlotKind):
        """Offers the modifiers that can change a plot of the given kind."""
        super().__init__()

        self.candidate_modifiers = {name: modifier for name, modifier in MODIFIERS.items() if kind in modifier.applies_to}

        self.setWindowTitle("Create a Plot Modifier")

        # This has to be defined first because it depends on the next combo box
        # for its options.
        self.modifierValueLabel = QLabel("Select the value for that modifier.")
        self.modifierValueComboBox = QComboBox()

        self.modifierLabel = QLabel("Select a modifier.")
        self.modifierComboBox = QComboBox()
        self.modifierComboBox.currentTextChanged.connect(self.onChangeModifier)

        for key in self.candidate_modifiers.keys():
            self.modifierComboBox.addItem(key)

        self.createButton = QPushButton("Create")
        self.createButton.clicked.connect(self.onCreate)

        self.layout = QFormLayout(self)
        self.layout.addRow(self.modifierLabel, self.modifierComboBox)
        self.layout.addRow(self.modifierValueLabel, self.modifierValueComboBox)
        self.layout.addRow(self.createButton)

    def onChangeModifier(self):
        self.modifierValueComboBox.clear()
        modifier_options = self.candidate_modifiers[self.modifierComboBox.currentText()].options()
        for option in modifier_options:
            self.modifierValueComboBox.addItem(option)

    def onCreate(self):
        self.done(QDialog.DialogCode.Accepted)

    @property
    def proposed_modifier(self) -> PlotModifier:
        cls = self.candidate_modifiers[self.modifierComboBox.currentText()]
        return cls(self.modifierValueComboBox.currentText())



