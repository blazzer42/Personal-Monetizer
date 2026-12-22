"""Rebuild ``config/templates/vendor/illustration-objects.json`` from Noto Emoji.

Usage: npm pack @iconify-json/noto && tar xzf iconify-json-noto-*.tgz
       python scripts/build_illustration_set.py package/icons.json

Keeps everyday objects and drops what would mislead or date a post: flags, faces, arrows, letters,
weapons, religious symbols and little chart icons (an illustration must not look like data).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

OUTPUT = Path(__file__).resolve().parents[1] / "config" / "templates" / "vendor" / "illustration-objects.json"

OBJECTS = """
money-bag coin credit-card dollar-banknote euro-banknote pound-banknote yen-banknote money-with-wings bank receipt
gem-stone treasure-chest slot-machine balance-scale ledger abacus trophy crown key locked unlocked briefcase
house house-with-garden houses derelict-house building-construction hotel office-building department-store
convenience-store factory hospital school classical-building stadium castle church cityscape statue-of-liberty
bridge-at-night door window bed couch-and-lamp chair bathtub toilet elevator ladder brick wood
automobile sport-utility-vehicle pickup-truck delivery-truck articulated-lorry bus taxi police-car ambulance tractor
racing-car motorcycle motor-scooter bicycle kick-scooter fuel-pump oil-drum high-speed-train locomotive metro tram
airplane small-airplane helicopter rocket satellite parachute ship passenger-ship ferry sailboat motor-boat anchor
horizontal-traffic-light vertical-traffic-light construction barber-pole wheel
laptop desktop-computer mobile-phone telephone fax-machine printer keyboard computer-mouse floppy-disk optical-disk
television radio camera movie-camera film-projector studio-microphone headphone video-game joystick battery
low-battery electric-plug light-bulb flashlight candle satellite-antenna robot mechanical-arm gear nut-and-bolt magnet
hammer hammer-and-wrench wrench screwdriver toolbox pick shovel axe carpentry-saw chains link hook clamp
shopping-cart shopping-bags basket package wrapped-gift luggage backpack handbag purse t-shirt jeans dress coat
running-shoe high-heeled-shoe hiking-boot necktie glasses sunglasses watch ring lipstick lotion-bottle soap toothbrush
broom bucket umbrella umbrella-on-ground
bread baguette-bread croissant cheese-wedge egg butter bacon cut-of-meat poultry-leg hamburger french-fries pizza
hot-dog taco sandwich popcorn chocolate-bar cookie doughnut ice-cream birthday-cake honey-pot canned-food salt
red-apple banana grapes strawberry tangerine lemon avocado tomato potato carrot ear-of-corn onion mushroom
sheaf-of-rice cooked-rice spaghetti sushi hot-beverage beer-mug wine-glass bottle-with-popping-cork cocktail-glass
glass-of-milk cup-with-straw fork-and-knife-with-plate cooking takeout-box beans peanuts coconut olive
pill syringe stethoscope adhesive-bandage thermometer microscope test-tube dna x-ray tooth brain lungs wheelchair-symbol
manual-wheelchair crutch baby-bottle teddy-bear petri-dish microbe
books open-book newspaper rolled-up-newspaper envelope postbox open-mailbox-with-raised-flag
clipboard scroll page-facing-up memo pencil fountain-pen paperclip scissors file-cabinet card-file-box
graduation-cap ballot-box-with-ballot megaphone bell magnifying-glass-tilted-left telescope compass world-map
globe-showing-americas globe-showing-asia-australia globe-showing-europe-africa alarm-clock hourglass-not-done
stopwatch mantelpiece-clock name-badge label ticket admission-tickets wastebasket shield fire-extinguisher
puzzle-piece game-die bullseye chess-pawn crystal-ball magic-wand balloon party-popper kite yarn thread framed-picture
artist-palette clapper-board guitar musical-keyboard violin trumpet drum performing-arts circus-tent carousel-horse
ferris-wheel roller-coaster tent beach-with-umbrella fishing-pole
soccer-ball basketball american-football baseball tennis flag-in-hole boxing-glove sports-medal ice-skate skis
deciduous-tree evergreen-tree palm-tree potted-plant seedling cactus sunflower tulip rose fallen-leaf four-leaf-clover
mountain snow-capped-mountain volcano desert desert-island national-park sunrise-over-mountains water-wave
sun cloud cloud-with-rain cloud-with-lightning snowflake snowman tornado rainbow fire droplet full-moon crescent-moon
ringed-planet comet high-voltage ice rock
cow ox pig ewe goat chicken rooster hatching-chick duck turkey horse dog rabbit fish shrimp crab lobster octopus whale
dolphin shark penguin bear polar-bear lion tiger elephant giraffe camel kangaroo koala panda sloth turtle snail
honeybee butterfly ant owl eagle dove parrot beaver unicorn dragon t-rex
person older-person baby child family office-worker factory-worker construction-worker farmer cook health-worker
scientist technologist teacher student judge mechanic pilot firefighter police-officer astronaut artist detective
handshake raised-hand footprints
christmas-tree jack-o-lantern firecracker fireworks sled billed-cap top-hat military-helmet
rescue-workers-helmet safety-vest nesting-dolls moai amphora crossed-swords hole mouse-trap
water-pistol playground-slide seat ring-buoy oncoming-automobile motorway railway-track station
airplane-departure airplane-arrival
""".split()


def main(source: str) -> None:
    data = json.loads(Path(source).read_text(encoding="utf-8"))
    kept = {}
    for name in sorted(set(OBJECTS)):
        icon = data["icons"].get(name)
        if icon:
            kept[name] = icon["body"]
    OUTPUT.write_text(json.dumps(kept, separators=(",", ":")), encoding="utf-8")
    print(f"{len(kept)} objects, {OUTPUT.stat().st_size / 1e6:.1f} MB; unknown names skipped: {sorted(set(OBJECTS) - set(kept))}")


if __name__ == "__main__":
    main(sys.argv[1])
